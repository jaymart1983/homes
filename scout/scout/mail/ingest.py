"""The mail ingest run: each R2 object reaches the correct mailbox, at most one copy (work package M3).

Design: subsystem-mail.md section 5.2. The Email Worker stores each inbound message in R2. One run of
this module moves the stored messages into the Stalwart mail server.

Steps of one run:
1. Take the advisory lock. A run that does not get the lock stops at once. Thus only one run is active.
2. List each object of the bucket (each list page).
3. For each object, in key order (the receive order):
   a. Status delivered or held: the message is in a mailbox. Delete the object. Do not deliver again.
   b. Status delivering or held_failed: an earlier attempt has no recorded end. Search the mailboxes for
      the header X-Scout-R2-Key with this key (the dedupe check). If the message is there, write the end
      status and delete the object. The check starts only DEDUPE_GRACE_S after the attempt, because the
      mail server can need some seconds to file a message that it accepted.
   c. Read the object. Add the headers X-Scout-Edge and X-Scout-R2-Key (scout.mail.edge_verdict).
   d. Write status delivering. Then deliver by SMTP with the envelope of the object metadata.
   e. SMTP 250: write delivered. Delete the object.
   f. SMTP 4xx or no connection: write pending. Keep the object. The next run tries again.
   g. No reply after the message data left: keep delivering. The next run does the dedupe check.
   h. SMTP 5xx: import the message into the Held mailbox of the recipient (JMAP Email/import).
      Write held, delete the object and write one alert. If the import fails: write held_failed and keep
      the object. A later run tries the import again each hour. It never tries SMTP again.
4. One time each day: write an alert for objects older than 2 days and for held_failed messages.

No message loss: the job deletes an object only after status delivered or held. Each failure keeps the
object. The 30-day lifecycle rule of the bucket is a safety limit only.

At most one copy: the status delivering is in the database before the first SMTP command. A stop at any
later point leaves delivering, and the next run does the dedupe check before a new delivery.

The module opens no connection. The store (scout.mail.r2), the SMTP delivery (scout.egress.mail_smtp) and
the mailbox (JmapMailbox below, through scout.egress.mail_jmap) do that. No log line holds a mail address,
a subject or a message byte.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from scout.egress.mail_jmap import MAX_IMPORT_UPLOAD_BYTES
from scout.egress.mail_smtp import ACCEPTED, PERMANENT, TEMPORARY, SmtpResult
from scout.mail.edge_verdict import EDGE_HEADER, KEY_HEADER, Stamped, normalize_address, stamp
from scout.mail.jmap import JmapAccount, JmapClient, JmapMethodError, ref
from scout.mail.r2 import KEY_RE, ObjectInfo, ObjectStore, R2AuthFailed, R2Error

log = logging.getLogger("scout.mail.ingest")

# Advisory lock of the run: pg_try_advisory_lock(LOCK_NS, LOCK_ID). The text "SMAI" in ASCII.
LOCK_NS = 0x534D4149
LOCK_ID = 1
# Wait after a delivery attempt before the dedupe check decides that the message is not in a mailbox.
DEDUPE_GRACE_S = 90.0
# The dedupe check searches messages that arrived after the attempt time minus this margin.
DEDUPE_MARGIN = timedelta(minutes=10)
# A run ends after this time. The next run continues with the remaining objects.
RUN_BUDGET_S = 240.0
# A held_failed message gets a new import attempt after this time.
HELD_RETRY_S = 3600.0
# The daily check writes an alert for each object older than this (design 5.2 step 4).
OLD_OBJECT_AGE = timedelta(days=2)
# The run writes a "stalled" alert when no complete list worked for this time.
STALLED_AFTER = timedelta(hours=1)
# Finished rows stay this long after the object delete. Then the daily check removes them.
ROW_RETENTION = timedelta(days=180)
HELD_MAILBOX = "Held"
DEFAULT_ALERTS_ADDRESS = "alerts@scoutguide.net"
FALLBACK_SLOT = "owner"
LOCAL_TZ = ZoneInfo("America/Denver")
ERROR_MAX = 500

Hook = Callable[[str, str], Awaitable[None]]


def utcnow() -> datetime:
    return datetime.now(UTC)


class Smtp(Protocol):
    async def deliver(self, sender: str, recipient: str, data: bytes) -> SmtpResult: ...


class Mailbox(Protocol):
    """The mailbox side of the run. JmapMailbox is the real one."""

    async def find_by_key(self, r2_key: str, since: datetime) -> bool: ...

    async def import_held(self, slot: str, data: bytes, received_at: datetime) -> None: ...


@dataclass(frozen=True)
class IngestConfig:
    alerts_address: str = DEFAULT_ALERTS_ADDRESS
    dedupe_grace_s: float = DEDUPE_GRACE_S
    run_budget_s: float = RUN_BUDGET_S
    held_retry_s: float = HELD_RETRY_S


@dataclass
class IngestResult:
    """Counts of one run."""

    locked_out: bool = False
    error: str | None = None
    listed: int = 0
    foreign: int = 0
    delivered: int = 0
    found: int = 0
    held: int = 0
    held_failed: int = 0
    pending: int = 0
    waiting: int = 0
    cleaned: int = 0
    failed: int = 0
    stopped_early: bool = False

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class _Run:
    conn: AsyncConnection
    store: ObjectStore
    smtp: Smtp
    mailbox: Mailbox
    config: IngestConfig
    now: Callable[[], datetime]
    hook: Hook | None
    result: IngestResult = field(default_factory=IngestResult)
    allowed: list[tuple[str, bool]] = field(default_factory=list)
    slots: dict[str, str] = field(default_factory=dict)  # normalized address -> slot
    alerts: set[str] = field(default_factory=set)


def key_time(key: str) -> datetime | None:
    """Return the receive time in the object key, or None when the key has no valid time."""
    try:
        stamp_text = key.split("/", 1)[1].split("-", 1)[0]
        return datetime.strptime(stamp_text[:15], "%Y%m%dT%H%M%S").replace(tzinfo=UTC)
    except (IndexError, ValueError):
        return None


def _clip(text: str) -> str:
    return text[:ERROR_MAX]


# Database -------------------------------------------------------------------------------------------


async def _fetch(conn: AsyncConnection, query: str, params: Any = None) -> list[dict[str, Any]]:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(query, params)
        return await cur.fetchall()


async def _notify(conn: AsyncConnection, kind: str, title: str, body: str, refs: Mapping[str, Any]) -> None:
    """Write one admin alert. A second alert with the same kind and refs is not written."""
    await conn.execute(
        """
        INSERT INTO ops.notification (user_id, kind, severity, title, body, link, refs)
        SELECT NULL, %(kind)s, 'alert', %(title)s, %(body)s, '/mail', %(refs)s
         WHERE NOT EXISTS (SELECT 1 FROM ops.notification WHERE kind = %(kind)s AND refs @> %(refs)s)
        """,
        {"kind": kind, "title": title[:200], "body": body[:4000], "refs": Jsonb(dict(refs))},
    )


async def _set_state(conn: AsyncConnection, now: datetime, *, listed: int | None, error: str | None) -> None:
    await conn.execute(
        """
        UPDATE ops.mail_ingest_state
           SET last_run_at = %(now)s,
               last_list_ok_at = CASE WHEN %(ok)s THEN %(now)s ELSE last_list_ok_at END,
               objects_listed = CASE WHEN %(ok)s THEN %(listed)s ELSE objects_listed END,
               list_fail_since = CASE WHEN %(ok)s THEN NULL ELSE coalesce(list_fail_since, %(now)s) END,
               last_error = %(error)s,
               updated_at = %(now)s
        """,
        {"now": now, "ok": listed is not None, "listed": listed, "error": _clip(error) if error else None},
    )


async def _start_attempt(run: _Run, key: str, sender: str, recipient: str, size: int, st: Stamped) -> None:
    """Write status delivering before the first SMTP command or the import."""
    await run.conn.execute(
        """
        INSERT INTO ops.mail_ingest (r2_key, envelope_sender, envelope_recipient, size_bytes, message_id,
                                     edge_verdict, status, attempts, first_seen_at, delivering_at, updated_at)
        VALUES (%(key)s, %(sender)s, %(rcpt)s, %(size)s, %(mid)s, %(edge)s, 'delivering', 1,
                %(now)s, %(now)s, %(now)s)
        ON CONFLICT (r2_key) DO UPDATE
           SET status = 'delivering', attempts = ops.mail_ingest.attempts + 1, delivering_at = %(now)s,
               envelope_sender = EXCLUDED.envelope_sender, envelope_recipient = EXCLUDED.envelope_recipient,
               size_bytes = EXCLUDED.size_bytes, message_id = EXCLUDED.message_id,
               edge_verdict = EXCLUDED.edge_verdict, updated_at = %(now)s
         WHERE ops.mail_ingest.status NOT IN ('delivered', 'held')
        """,
        {
            "key": key,
            "sender": sender[:1024],
            "rcpt": recipient[:1024],
            "size": size,
            "mid": (st.message_id or "")[:1024] or None,
            "edge": st.edge_value[:200],
            "now": run.now(),
        },
    )


async def _finish(run: _Run, key: str, status: str, delivery: str, note: str | None = None) -> None:
    """Write the end status delivered or held."""
    now = run.now()
    await run.conn.execute(
        """
        UPDATE ops.mail_ingest
           SET status = %s, delivery = %s, finished_at = %s, last_error = %s, updated_at = %s
         WHERE r2_key = %s
        """,
        (status, delivery, now, _clip(note) if note else None, now, key),
    )


async def _set_open(run: _Run, key: str, status: str | None, error: str) -> None:
    """Write an open status (pending, held_failed) or only the error text (status None)."""
    await run.conn.execute(
        """
        UPDATE ops.mail_ingest
           SET status = coalesce(%s, status), last_error = %s, updated_at = %s
         WHERE r2_key = %s AND status NOT IN ('delivered', 'held')
        """,
        (status, _clip(error), run.now(), key),
    )


async def _delete_object(run: _Run, key: str) -> None:
    """Delete the R2 object of a finished message. A failure keeps the object for the next run."""
    try:
        await run.store.delete(key)
    except R2Error as exc:
        log.warning("The R2 object of a finished message was not deleted. The next run tries again: %s", exc)
        return
    await run.conn.execute(
        "UPDATE ops.mail_ingest SET object_deleted_at = %s, updated_at = %s WHERE r2_key = %s",
        (run.now(), run.now(), key),
    )


# One object -----------------------------------------------------------------------------------------


def _slot_for(run: _Run, recipient: str) -> str:
    """Return the account slot of the recipient. An alias or an unknown address gives the owner."""
    normal = normalize_address(recipient)
    return run.slots.get(normal or "", FALLBACK_SLOT)


async def _hold(run: _Run, key: str, recipient: str, st: Stamped, reason: str) -> None:
    """Put the message into the Held mailbox of the recipient. Design 5.2 steps 10 and 11."""
    slot = _slot_for(run, recipient)
    try:
        await run.mailbox.import_held(slot, st.data, run.now())
    except Exception as exc:  # noqa: BLE001 - each import failure keeps the object.
        detail = type(exc).__name__
        if isinstance(exc, JmapMethodError):
            detail = f"{detail} {exc.error_type}"
        await _set_open(run, key, "held_failed", f"{reason}. Held import failed: {detail}")
        await _notify(
            run.conn,
            "mail.held_failed",
            "1 message cannot be delivered or held",
            "The mail server refused the message, and the import into Held failed. "
            "The message stays in R2. The job tries the import again each hour.",
            {"r2_key": key},
        )
        run.result.held_failed += 1
        log.error("The Held import of one message failed (%s). The object stays in R2.", detail)
        return
    await _finish(run, key, "held", "import", reason)
    await _notify(
        run.conn,
        "mail.held",
        "1 message held. Open Held.",
        f"The mail server refused one message for the account {slot}. The message is in the folder Held.",
        {"r2_key": key},
    )
    run.result.held += 1
    await _delete_object(run, key)


async def _process(run: _Run, obj: ObjectInfo, row: Mapping[str, Any] | None) -> None:
    key = obj.key
    now = run.now()
    status = row["status"] if row else None

    if status in ("delivered", "held"):
        # The message is in a mailbox. Only the object delete is open.
        await _delete_object(run, key)
        run.result.cleaned += 1
        return

    if status == "held_failed":
        assert row is not None
        if (now - row["updated_at"]).total_seconds() < run.config.held_retry_s:
            run.result.held_failed += 1
            return

    if status in ("delivering", "held_failed"):
        assert row is not None
        started = row["delivering_at"] or row["updated_at"]
        if status == "delivering" and (now - started).total_seconds() < run.config.dedupe_grace_s:
            run.result.waiting += 1
            return
        # The dedupe check. An error here stops the work on this object. No second delivery occurs.
        if await run.mailbox.find_by_key(key, started - DEDUPE_MARGIN):
            if status == "held_failed":
                await _finish(run, key, "held", "found", row["last_error"])
            else:
                await _finish(run, key, "delivered", "found")
            run.result.found += 1
            await _delete_object(run, key)
            return

    stored = await run.store.get(key)
    if stored is None:
        # The object is gone (a delete from outside, or the lifecycle rule). Nothing can be delivered.
        log.warning("One listed R2 object does not exist at the read. The run continues.")
        return
    declared = stored.metadata.get("raw-size", "")
    if len(stored.data) != obj.size or (declared.isdigit() and int(declared) != len(stored.data)):
        raise R2Error("The object size differs from the listed size. The job reads it again at the next run.")

    sender = stored.metadata.get("mail-from", "").strip() or "<>"
    recipient = stored.metadata.get("rcpt-to", "").strip()
    normal = normalize_address(recipient)
    st = stamp(
        stored.data, r2_key=key, to_alerts=normal is not None and normal in run.alerts, allowed=run.allowed
    )
    await _start_attempt(run, key, sender, recipient, len(stored.data), st)
    if run.hook is not None:
        await run.hook("before_delivery", key)

    if status == "held_failed":
        assert row is not None
        await _hold(
            run, key, recipient, st, (row["last_error"] or "refused").split(". Held import failed")[0]
        )
        return
    if normal is None:
        await _hold(run, key, recipient, st, "The object has no valid recipient")
        return

    outcome = await run.smtp.deliver(sender, recipient, st.data)
    if run.hook is not None:
        await run.hook("after_delivery", key)
    if outcome.outcome == ACCEPTED:
        await _finish(run, key, "delivered", "smtp")
        run.result.delivered += 1
        await _delete_object(run, key)
    elif outcome.outcome == TEMPORARY:
        await _set_open(run, key, "pending", outcome.summary())
        run.result.pending += 1
    elif outcome.outcome == PERMANENT:
        await _hold(run, key, recipient, st, outcome.summary())
    else:
        # Unknown: the status stays delivering. The next run does the dedupe check.
        await _set_open(run, key, None, outcome.summary())
        run.result.waiting += 1


# Daily check ----------------------------------------------------------------------------------------


async def _daily_check(run: _Run, objects: list[ObjectInfo]) -> None:
    now = run.now()
    day = now.astimezone(LOCAL_TZ).date()
    cur = await run.conn.execute(
        """
        UPDATE ops.mail_ingest_state SET last_daily_check_on = %s
         WHERE last_daily_check_on IS DISTINCT FROM %s
        """,
        (day, day),
    )
    if cur.rowcount == 0:
        return
    old = 0
    for obj in objects:
        at = key_time(obj.key)
        if at is not None and now - at > OLD_OBJECT_AGE:
            old += 1
    if old:
        await _notify(
            run.conn,
            "mail.object_old",
            f"{old} mail objects wait in R2 for more than 2 days",
            "The ingest job did not deliver these messages. Read scout/ops/runbooks/mail-ingest.md, "
            "section 'An alert about old objects'.",
            {"day": day.isoformat()},
        )
    rows = await _fetch(
        run.conn,
        # A failure of the last 20 hours has its own alert already.
        "SELECT count(*) AS n FROM ops.mail_ingest"
        " WHERE status = 'held_failed' AND object_deleted_at IS NULL AND first_seen_at < %s",
        (now - timedelta(hours=20),),
    )
    if rows[0]["n"]:
        await _notify(
            run.conn,
            "mail.held_failed",
            f"{rows[0]['n']} messages cannot be delivered or held",
            "The messages stay in R2. The job tries the import into Held again each hour.",
            {"day": day.isoformat()},
        )
    await run.conn.execute(
        "DELETE FROM ops.mail_ingest WHERE status IN ('delivered', 'held') AND object_deleted_at < %s",
        (now - ROW_RETENTION,),
    )


# The run --------------------------------------------------------------------------------------------

STALLED_KIND = "mail.ingest_stalled"
STALLED_TITLE = "The mail ingest job cannot list R2 for more than 1 hour"
STALLED_BODY = "New mail waits in R2. Check the global pause, the provider r2-mail-inbound and the network."


async def notify_stalled(conn: AsyncConnection, now: datetime, title: str, body: str) -> None:
    """Write the alert mail.ingest_stalled. Each day (America/Denver) gets one alert at most."""
    day = now.astimezone(LOCAL_TZ).date().isoformat()
    await _notify(conn, STALLED_KIND, title, body, {"day": day})


async def _fail_run(run: _Run, exc: Exception) -> None:
    now = run.now()
    text = str(exc) if isinstance(exc, R2Error) else type(exc).__name__
    run.result.error = _clip(text)
    await _set_state(run.conn, now, listed=None, error=text)
    day = now.astimezone(LOCAL_TZ).date().isoformat()
    if isinstance(exc, R2AuthFailed):
        await _notify(
            run.conn,
            "mail.ingest_auth",
            "The mail ingest job cannot read R2",
            "R2 refused the token of the worker. New mail waits in R2. Check the R2 token in worker.env.",
            {"day": day},
        )
        return
    rows = await _fetch(run.conn, "SELECT last_list_ok_at, list_fail_since FROM ops.mail_ingest_state")
    # A job that never read the list has no last_list_ok_at. Then the time of the first failed run counts.
    since = (rows[0]["last_list_ok_at"] or rows[0]["list_fail_since"]) if rows else None
    if since is not None and now - since > STALLED_AFTER:
        await notify_stalled(run.conn, now, STALLED_TITLE, STALLED_BODY)


async def _run_locked(run: _Run) -> None:
    started = time.monotonic()
    try:
        objects = await run.store.list_objects()
    except R2Error as exc:
        log.warning("The mail ingest run cannot list the bucket: %s", exc)
        await _fail_run(run, exc)
        return
    valid = [o for o in objects if KEY_RE.fullmatch(o.key)]
    run.result.listed = len(valid)
    run.result.foreign = len(objects) - len(valid)
    if run.result.foreign:
        log.warning(
            "The bucket holds %s objects with a key that is not of the mail edge contract. "
            "The job skips them.",
            run.result.foreign,
        )
    rows = {
        r["r2_key"]: r
        for r in await _fetch(
            run.conn,
            """
            SELECT r2_key, status, delivering_at, updated_at, last_error
              FROM ops.mail_ingest WHERE r2_key = ANY(%s)
            """,
            ([o.key for o in valid],),
        )
    }
    run.allowed = [
        (r["domain"], r["match_subdomains"])
        for r in await _fetch(run.conn, "SELECT domain, match_subdomains FROM ops.mail_alert_sender")
    ]
    alerts = normalize_address(run.config.alerts_address)
    run.alerts = {alerts} if alerts else set()
    for r in await _fetch(run.conn, "SELECT account_slot, kind, address FROM ops.mail_accounts"):
        normal = normalize_address(r["address"] or "")
        if normal is None:
            continue
        run.slots[normal] = r["account_slot"]
        if r["kind"] == "shared_alerts":
            run.alerts.add(normal)
    if alerts:
        run.slots.setdefault(alerts, "alerts")

    stop_error: Exception | None = None
    for obj in valid:
        if time.monotonic() - started > run.config.run_budget_s:
            run.result.stopped_early = True
            break
        try:
            await _process(run, obj, rows.get(obj.key))
        except R2Error as exc:
            # R2 does not answer. The other objects would fail in the same way. End the run.
            log.warning("The mail ingest run stops at an R2 error: %s", exc)
            await _set_open(run, obj.key, None, str(exc))
            stop_error = exc
            break
        except Exception as exc:  # noqa: BLE001 - one bad object must not stop the other objects.
            run.result.failed += 1
            log.exception(
                "The work on one mail object failed (%s). The object stays in R2.", type(exc).__name__
            )
            await _set_open(run, obj.key, None, f"error: {type(exc).__name__}")
    if stop_error is not None:
        await _fail_run(run, stop_error)
        return
    await _set_state(run.conn, run.now(), listed=len(objects), error=None)
    await _daily_check(run, valid)


async def run_ingest(
    pool: AsyncConnectionPool,
    store: ObjectStore,
    smtp: Smtp,
    mailbox: Mailbox,
    *,
    config: IngestConfig | None = None,
    now: Callable[[], datetime] = utcnow,
    hook: Hook | None = None,
) -> IngestResult:
    """Run one ingest pass. Return the counts. A second run at the same time returns locked_out.

    hook: tests use it to stop a run at a named point ("before_delivery", "after_delivery").
    """
    async with pool.connection() as conn:
        await conn.set_autocommit(True)
        cur = await conn.execute("SELECT pg_try_advisory_lock(%s, %s)", (LOCK_NS, LOCK_ID))
        row = await cur.fetchone()
        if not row or not row[0]:
            log.info("Another mail ingest run is active. This run stops.")
            return IngestResult(locked_out=True)
        run = _Run(conn, store, smtp, mailbox, config or IngestConfig(), now, hook)
        try:
            await _run_locked(run)
        finally:
            # A broken connection released the lock already. Then this statement fails, and that is correct.
            try:
                await conn.execute("SELECT pg_advisory_unlock(%s, %s)", (LOCK_NS, LOCK_ID))
            except Exception:  # noqa: BLE001
                log.warning("The advisory lock of the mail ingest run was not released by a statement.")
        r = run.result
        if r.delivered or r.held or r.held_failed or r.pending or r.found or r.failed or r.error:
            log.info(
                "Mail ingest run: listed %s, delivered %s, found %s, held %s, held_failed %s, pending %s, "
                "waiting %s, failed %s.",
                r.listed,
                r.delivered,
                r.found,
                r.held,
                r.held_failed,
                r.pending,
                r.waiting,
                r.failed,
            )
        return r


# JMAP mailbox ---------------------------------------------------------------------------------------


class JmapMailbox:
    """The dedupe check and the Held import through JMAP, with the worker keys of each account.

    accounts: slot -> JmapAccount (owner, wife, alerts, scout).
    """

    PAGE = 100
    MAX_SCAN = 20000
    # Each X-Scout-R2-Key header of the message, in message order. The job adds its header at the top,
    # so the first value is the value of the job. A later header with this name cannot change the result.
    HEADER_PROP = f"header:{KEY_HEADER}:asText:all"

    def __init__(self, client: JmapClient, accounts: Mapping[str, JmapAccount]) -> None:
        if FALLBACK_SLOT not in accounts:
            raise ValueError("The JMAP accounts must include the owner account.")
        self._client = client
        self._accounts = dict(accounts)

    async def find_by_key(self, r2_key: str, since: datetime) -> bool:
        """Return True when a message with the header X-Scout-R2-Key of this key is in a mailbox.

        The check reads each account, because an alias delivers into another account. It reads the
        stored header of each message that arrived after "since". It does not use the JMAP header
        filter, because a server can leave a custom header out of its search index.
        An error raises. The caller then does not deliver again.
        """
        after = since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        for account in self._accounts.values():
            position = 0
            while position < self.MAX_SCAN:
                query, got = await self._client.call(
                    account,
                    [
                        (
                            "Email/query",
                            {
                                "filter": {"after": after},
                                "sort": [{"property": "receivedAt", "isAscending": False}],
                                "position": position,
                                "limit": self.PAGE,
                            },
                        ),
                        (
                            "Email/get",
                            {"#ids": ref(0, "Email/query", "/ids"), "properties": [self.HEADER_PROP]},
                        ),
                    ],
                )
                for item in got.get("list") or []:
                    values = item.get(self.HEADER_PROP)
                    first = values[0] if isinstance(values, list) and values else None
                    if isinstance(first, str) and first.strip() == r2_key:
                        return True
                ids = query.get("ids") or []
                if len(ids) < self.PAGE:
                    break
                position += len(ids)
        return False

    async def _held_mailbox(self, account: JmapAccount) -> str:
        (got,) = await self._client.call(
            account, [("Mailbox/get", {"ids": None, "properties": ["name", "parentId", "role"]})]
        )
        for box in got.get("list") or []:
            if box.get("name") == HELD_MAILBOX and box.get("parentId") is None:
                return str(box["id"])
        (made,) = await self._client.call(
            account, [("Mailbox/set", {"create": {"held": {"name": HELD_MAILBOX, "parentId": None}}})]
        )
        created = (made.get("created") or {}).get("held")
        if not created or "id" not in created:
            raise RuntimeError("The mail server did not make the mailbox Held.")
        return str(created["id"])

    async def import_held(self, slot: str, data: bytes, received_at: datetime) -> None:
        """Import the raw message into the mailbox Held of the account. Raise when the import fails."""
        account = self._accounts.get(slot) or self._accounts[FALLBACK_SLOT]
        mailbox_id = await self._held_mailbox(account)
        # A complete inbound message can have 25 MiB. The default upload limit of the transport is less.
        blob = await self._client.upload(account, "message/rfc822", data, max_bytes=MAX_IMPORT_UPLOAD_BYTES)
        blob_id = blob.get("blobId")
        if not isinstance(blob_id, str):
            raise RuntimeError("The mail server gave no blob ID for the upload.")
        (done,) = await self._client.call(
            account,
            [
                (
                    "Email/import",
                    {
                        "emails": {
                            "held": {
                                "blobId": blob_id,
                                "mailboxIds": {mailbox_id: True},
                                "keywords": {},
                                "receivedAt": received_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                            }
                        }
                    },
                )
            ],
        )
        if (done.get("created") or {}).get("held"):
            return
        error = ((done.get("notCreated") or {}).get("held") or {}).get("type")
        if error == "alreadyExists":
            # The same message is in the account already. That is the wanted end state.
            return
        raise RuntimeError(f"The mail server did not import the message (JMAP error {error!r:.60}).")


__all__ = [
    "EDGE_HEADER",
    "KEY_HEADER",
    "IngestConfig",
    "IngestResult",
    "JmapMailbox",
    "run_ingest",
]
