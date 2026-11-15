"""Mail push listener of the worker (work package M8a, design subsystem-mail.md section 9.6).

The worker holds one JMAP EventSource stream for each personal mail account (owner and wife) on the
internal network mail-ingest. The stream of scout.egress.mail_events tells the worker that the data type
Email or EmailDelivery changed. The listener then does these steps for the account:

1. Email/changes since the stored Email state (ops.mail_accounts.jmap_state). Only created messages count.
2. Mailbox/get and Email/get (sender, subject, mailboxes, keywords) for the created messages.
3. The filter of select_notices(): which messages give a notification.
4. One transaction: one ops.outbox push row for each notice and each phone of the account user, the new
   Email state, and one NOTIFY on the channel scout_mail. The app sends that event to each open mail
   screen of the user (scout.api.mail_events), so the screen loads the new mail without a poll.
5. The push sender of scout.jobs.push runs at once. The push does not wait for the maintenance loop.

Filter rules:
- A message in Junk, Trash, Drafts, Sent or Quarantine gives no notification.
- A message with the keyword $seen or $draft gives no notification.
- A message in a thread that has the keyword $muted on one message gives no notification.
- A message in Held gives the notice "1 message held". An admin user does not get it from this module,
  because the ingest job (M3) already writes an admin alert for each held message.
- More than MAX_SINGLE notices in one step give one summary notification.
- With "Hide sender and subject" (ops.setting mail.push.hide.u<user id>), the text is only "New mail".
- No notification holds message text. The shared alerts mailbox has no stream.

State rules:
- The first step of an account stores the current state and sends nothing. Old mail gives no notification.
- The error cannotCalculateChanges stores the current state and sends nothing.
- The outbox dedupe key "push:mail:<slot>:<email id>" stops a second push when a step runs again.

Connection rules:
- After each new connection the listener runs one step, so an event during a gap is not lost.
- A connection is good only after that step completes with no error. An open stream with a step that
  fails is a fault. The wait grows, and the health check counts the time.
- The listener closes a stream after MAX_STREAM_AGE_S seconds and opens a new one. A revoked key thus
  gives HTTP 401 within that time (health check of design section 8). The limit does not need a stream
  event, so a server that sends only comment lines does not hold the stream open.
- A fault starts a new connection after a wait of 1 s to 30 s.
- run() never returns and never raises, so a mail fault cannot stop the worker.

Settings (worker.env): SCOUT_MAIL_LISTENER=on, MAIL_JMAP_KEY_OWNER, MAIL_JMAP_ACCOUNT_OWNER,
MAIL_JMAP_KEY_WIFE, MAIL_JMAP_ACCOUNT_WIFE and the optional SCOUT_MAIL_INGEST_JMAP_URL.
No log line holds a key, a sender, a subject or an address.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from scout.egress.mail_events import JmapEventStream, StreamEvent
from scout.egress.mail_jmap import JmapTransport, MailAuthFailed, MailJmapError, MailUnavailable
from scout.jobs import push as push_core
from scout.jobs.config import WorkerConfigError, _read
from scout.mail.health import ListenerHealth
from scout.mail.jmap import JmapAccount, JmapClient, JmapMethodError, JmapProtocolError

log = logging.getLogger("scout.mail.listener")

PERSONAL_SLOTS = ("owner", "wife")
CHANNEL = "scout_mail"
WATCHED_TYPES = frozenset({"Email", "EmailDelivery"})
# The JMAP listener of Stalwart on the network mail-ingest. Keep it equal to scout.jobs.mail.DEFAULT_JMAP_URL.
DEFAULT_JMAP_URL = "http://172.30.240.18:8080/jmap/"
MAX_STREAM_AGE_S = 120.0
BACKOFF_MIN_S = 1.0
BACKOFF_MAX_S = 30.0
HEALTH_EVERY_S = 30.0
MAX_CHANGES = 100
MAX_CHANGE_CALLS = 20
GET_BATCH = 50
# More notices than this in one step give one summary notification.
MAX_SINGLE = 5
# The mute check reads at most this many threads and messages in one step.
MAX_MUTE_THREADS = 20
MAX_MUTE_EMAILS = 400
IGNORED_ROLES = frozenset({"junk", "trash", "drafts", "sent"})
IGNORED_NAMES = frozenset({"quarantine"})
HELD_NAME = "held"
MUTED_KEYWORD = "$muted"


def hide_setting_key(user_id: int) -> str:
    """Return the ops.setting key of "Hide sender and subject" for one user. The value is true or false."""
    return f"mail.push.hide.u{int(user_id)}"


# ---------------------------------------------------------------- JMAP reads


@dataclass(frozen=True)
class Changes:
    """Result of fetch_changes(). reset is True when the server cannot calculate the changes."""

    state: str
    created: tuple[str, ...] = ()
    reset: bool = False


@dataclass(frozen=True)
class NewMail:
    """One created message, as far as the filter needs it. It holds no message text."""

    email_id: str
    thread_id: str
    mailbox_ids: tuple[str, ...]
    keywords: frozenset[str]
    sender: str
    subject: str


@dataclass(frozen=True)
class Notice:
    """One notification to queue. kind is "mail", "held" or "summary"."""

    kind: str
    email_id: str = ""
    thread_id: str = ""
    sender: str = ""
    subject: str = ""
    count: int = 1
    mailbox_id: str | None = None


def _state(args: Mapping[str, Any], name: str) -> str:
    value = args.get(name)
    if not isinstance(value, str) or not value:
        raise JmapProtocolError(f"The JMAP response has no {name} text.")
    return value


async def current_state(client: JmapClient, account: JmapAccount) -> str:
    """Return the current Email state of the account. The call reads no message."""
    (answer,) = await client.call(account, [("Email/get", {"ids": [], "properties": ["id"]})])
    return _state(answer, "state")


async def fetch_changes(client: JmapClient, account: JmapAccount, since: str) -> Changes:
    """Return the IDs of the messages that were created since the state, and the new state."""
    created: list[str] = []
    destroyed: set[str] = set()
    state = since
    for _ in range(MAX_CHANGE_CALLS):
        try:
            (answer,) = await client.call(
                account, [("Email/changes", {"sinceState": state, "maxChanges": MAX_CHANGES})]
            )
        except JmapMethodError as exc:
            if exc.error_type != "cannotCalculateChanges":
                raise
            return Changes(state=await current_state(client, account), reset=True)
        state = _state(answer, "newState")
        created.extend(i for i in answer.get("created") or [] if isinstance(i, str))
        destroyed.update(i for i in answer.get("destroyed") or [] if isinstance(i, str))
        if not answer.get("hasMoreChanges"):
            seen: set[str] = set()
            ids = [i for i in created if i not in destroyed and not (i in seen or seen.add(i))]
            return Changes(state=state, created=tuple(ids))
    # Too many changes for one step, for example an import of old mail. Start again at the current state.
    return Changes(state=await current_state(client, account), reset=True)


def _sender(value: Any) -> str:
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                name, email = item.get("name"), item.get("email")
                if isinstance(name, str) and name.strip():
                    return name
                if isinstance(email, str) and email.strip():
                    return email
    return ""


async def describe(
    client: JmapClient, account: JmapAccount, ids: Sequence[str]
) -> tuple[list[NewMail], list[dict[str, Any]]]:
    """Return the created messages that still exist, and the mailbox list of the account."""
    mails: list[NewMail] = []
    boxes: list[dict[str, Any]] = []
    for start in range(0, len(ids), GET_BATCH):
        calls: list[tuple[str, dict[str, Any]]] = [
            (
                "Email/get",
                {
                    "ids": list(ids[start : start + GET_BATCH]),
                    "properties": ["id", "threadId", "mailboxIds", "keywords", "from", "subject"],
                },
            )
        ]
        if start == 0:
            calls.append(
                ("Mailbox/get", {"ids": None, "properties": ["id", "name", "role", "unreadThreads"]})
            )
        answers = await client.call(account, calls)
        if start == 0:
            boxes = [m for m in answers[1].get("list") or [] if isinstance(m, dict)]
        for e in answers[0].get("list") or []:
            if not isinstance(e, dict) or not isinstance(e.get("id"), str):
                continue
            box_ids = e.get("mailboxIds") if isinstance(e.get("mailboxIds"), dict) else {}
            words = e.get("keywords") if isinstance(e.get("keywords"), dict) else {}
            mails.append(
                NewMail(
                    email_id=e["id"],
                    thread_id=e["threadId"] if isinstance(e.get("threadId"), str) else "",
                    mailbox_ids=tuple(k for k, v in box_ids.items() if v),
                    keywords=frozenset(k.lower() for k, v in words.items() if v),
                    sender=_sender(e.get("from")),
                    subject=e["subject"] if isinstance(e.get("subject"), str) else "",
                )
            )
    return mails, boxes


async def muted_threads(client: JmapClient, account: JmapAccount, thread_ids: Sequence[str]) -> set[str]:
    """Return the threads that have the keyword $muted on one message or more."""
    wanted = [t for t in dict.fromkeys(thread_ids) if t][:MAX_MUTE_THREADS]
    if not wanted:
        return set()
    (threads,) = await client.call(account, [("Thread/get", {"ids": wanted})])
    email_ids: list[str] = []
    for t in threads.get("list") or []:
        if isinstance(t, dict) and isinstance(t.get("emailIds"), list):
            email_ids.extend(i for i in t["emailIds"] if isinstance(i, str))
    muted: set[str] = set()
    email_ids = email_ids[:MAX_MUTE_EMAILS]
    for start in range(0, len(email_ids), GET_BATCH):
        (answer,) = await client.call(
            account,
            [
                (
                    "Email/get",
                    {"ids": email_ids[start : start + GET_BATCH], "properties": ["threadId", "keywords"]},
                )
            ],
        )
        for e in answer.get("list") or []:
            if not isinstance(e, dict) or not isinstance(e.get("keywords"), dict):
                continue
            if any(v and k.lower() == MUTED_KEYWORD for k, v in e["keywords"].items()):
                muted.add(str(e.get("threadId") or ""))
    muted.discard("")
    return muted


# ---------------------------------------------------------------- filter


def _box_kind(box: Mapping[str, Any]) -> str:
    """Return "ignored", "held" or "normal" for one mailbox."""
    role = box.get("role")
    name = box.get("name")
    if isinstance(role, str) and role.lower() in IGNORED_ROLES:
        return "ignored"
    label = name.strip().lower() if isinstance(name, str) else ""
    if label in IGNORED_NAMES:
        return "ignored"
    if label == HELD_NAME and not role:
        return "held"
    return "normal"


def candidates(mails: Sequence[NewMail], boxes: Sequence[Mapping[str, Any]]) -> list[tuple[NewMail, str]]:
    """Return the messages that can give a notification, each with "mail" or "held".

    A message in a mailbox that the listener does not know gives no notification.
    """
    kinds = {b["id"]: _box_kind(b) for b in boxes if isinstance(b.get("id"), str)}
    out: list[tuple[NewMail, str]] = []
    for mail in mails:
        if not mail.mailbox_ids or mail.keywords & {"$seen", "$draft"}:
            continue
        found = [kinds.get(i) for i in mail.mailbox_ids]
        if None in found or "ignored" in found:
            continue
        out.append((mail, "held" if "held" in found else "mail"))
    return out


def select_notices(
    mails: Sequence[NewMail],
    boxes: Sequence[Mapping[str, Any]],
    muted: set[str] | frozenset[str],
    *,
    is_admin: bool,
) -> list[Notice]:
    """Apply the filter rules of the module text. Return the notices in message order."""
    notices: list[Notice] = []
    held_box = next((b["id"] for b in boxes if _box_kind(b) == "held" and isinstance(b.get("id"), str)), None)
    for mail, kind in candidates(mails, boxes):
        if kind == "held":
            if not is_admin:
                notices.append(Notice("held", email_id=mail.email_id, mailbox_id=held_box))
            continue
        if mail.thread_id in muted:
            continue
        notices.append(
            Notice(
                "mail",
                email_id=mail.email_id,
                thread_id=mail.thread_id or mail.email_id,
                sender=mail.sender,
                subject=mail.subject,
            )
        )
    plain = [n for n in notices if n.kind == "mail"]
    if len(plain) > MAX_SINGLE:
        summary = Notice("summary", email_id=plain[-1].email_id, count=len(plain))
        notices = [n for n in notices if n.kind != "mail"] + [summary]
    return notices


def inbox_unread(boxes: Sequence[Mapping[str, Any]]) -> int | None:
    """Return the count of unread threads of the Inbox, for the app badge."""
    for box in boxes:
        if box.get("role") == "inbox" and isinstance(box.get("unreadThreads"), int):
            return int(box["unreadThreads"])
    return None


def notice_payload(notice: Notice, *, hide: bool, badge: int | None) -> dict[str, Any]:
    """Return the push payload of one notice."""
    if notice.kind == "held":
        return push_core.mail_held_payload(notice.mailbox_id)
    if notice.kind == "summary":
        return push_core.mail_summary_payload(notice.count, badge=badge)
    return push_core.mail_payload(notice.sender, notice.subject, notice.thread_id, hide=hide, badge=badge)


# ---------------------------------------------------------------- store


class Store(Protocol):
    """The database calls of the listener. PgStore is the real one. Tests use a memory store."""

    async def load_state(self, slot: str) -> str | None: ...

    async def hide_content(self, user_id: int) -> bool: ...

    async def is_admin(self, user_id: int) -> bool: ...

    async def commit(
        self, slot: str, user_id: int, state: str, pushes: Sequence[tuple[str, Mapping[str, Any]]]
    ) -> int: ...


class PgStore:
    """The store on the worker pool (role scout_worker, autocommit connections)."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self.pool = pool

    async def personal_accounts(self) -> dict[str, tuple[int, str]]:
        """Return {slot: (user id, JMAP account ID)} of the personal rows of ops.mail_accounts."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT account_slot, user_id, jmap_account_id FROM ops.mail_accounts WHERE kind = 'personal'"
            )
            return {
                str(slot): (int(user_id), str(account)) for slot, user_id, account in await cur.fetchall()
            }

    async def load_state(self, slot: str) -> str | None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT jmap_state->>'Email' FROM ops.mail_accounts WHERE account_slot = %s", (slot,)
            )
            row = await cur.fetchone()
        return row[0] if row and row[0] else None

    async def hide_content(self, user_id: int) -> bool:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT value FROM ops.setting WHERE key = %s", (hide_setting_key(user_id),)
            )
            row = await cur.fetchone()
        return bool(row and row[0] is True)

    async def is_admin(self, user_id: int) -> bool:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT %s = ANY(coalesce(ops.admin_user_ids(), '{}'))", (user_id,))
            row = await cur.fetchone()
        return bool(row and row[0])

    async def commit(
        self, slot: str, user_id: int, state: str, pushes: Sequence[tuple[str, Mapping[str, Any]]]
    ) -> int:
        """Queue the pushes, store the Email state and notify the open mail screens. One transaction."""
        count = 0
        async with self.pool.connection() as conn, conn.transaction():
            for dedupe_prefix, payload in pushes:
                count += await push_core.queue_messages(conn, payload, dedupe_prefix, user_id=user_id)
            await conn.execute(
                """
                UPDATE ops.mail_accounts
                   SET jmap_state = jmap_state || %s, updated_at = now()
                 WHERE account_slot = %s
                """,
                (Jsonb({"Email": state}), slot),
            )
            await conn.execute("SELECT pg_notify(%s, %s)", (CHANNEL, str(int(user_id))))
        return count

    # Health store -------------------------------------------------------------------------------

    async def alert(self, kind: str, title: str, body: str, refs: Mapping[str, Any]) -> None:
        """Write one admin alert. A second alert with the same kind and refs is not written."""
        async with self.pool.connection() as conn:
            await conn.execute(
                """
                INSERT INTO ops.notification (user_id, kind, severity, title, body, link, refs)
                SELECT NULL, %(kind)s, 'alert', %(title)s, %(body)s, '/jobs', %(refs)s
                 WHERE NOT EXISTS (SELECT 1 FROM ops.notification WHERE kind = %(kind)s AND refs @> %(refs)s)
                """,
                {"kind": kind, "title": title[:200], "body": body[:4000], "refs": Jsonb(dict(refs))},
            )

    async def mark_auth_failed(self, slot: str) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                "UPDATE ops.mail_accounts SET auth_failed_at = now(), updated_at = now()"
                " WHERE account_slot = %s",
                (slot,),
            )

    async def clear_auth_failed(self, slot: str) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                "UPDATE ops.mail_accounts SET auth_failed_at = NULL, updated_at = now()"
                " WHERE account_slot = %s AND auth_failed_at IS NOT NULL",
                (slot,),
            )

    async def auth_marks(self) -> list[tuple[str, str]]:
        async with self.pool.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            await cur.execute(
                "SELECT account_slot, auth_failed_at FROM ops.mail_accounts WHERE auth_failed_at IS NOT NULL"
            )
            return [(str(r["account_slot"]), r["auth_failed_at"].isoformat()) for r in await cur.fetchall()]


# ---------------------------------------------------------------- one step


@dataclass
class StepResult:
    """Result of sync_account()."""

    created: int = 0
    notices: int = 0
    queued: int = 0
    reset: bool = False
    first: bool = False


async def sync_account(client: JmapClient, store: Store, account: JmapAccount, user_id: int) -> StepResult:
    """Run one step for the account: read the changes, queue the notifications, store the state."""
    slot = account.slot
    since = await store.load_state(slot)
    if since is None:
        await store.commit(slot, user_id, await current_state(client, account), [])
        log.info("The mail listener of the account %s stored its first state. It sends nothing.", slot)
        return StepResult(first=True)
    changes = await fetch_changes(client, account, since)
    if changes.reset:
        await store.commit(slot, user_id, changes.state, [])
        log.warning(
            "The mail listener of the account %s cannot read the changes since its last state. "
            "It starts again at the current state.",
            slot,
        )
        return StepResult(reset=True)
    if changes.state == since:
        return StepResult()
    result = StepResult(created=len(changes.created))
    pushes: list[tuple[str, Mapping[str, Any]]] = []
    if changes.created:
        mails, boxes = await describe(client, account, changes.created)
        possible = candidates(mails, boxes)
        muted = await muted_threads(client, account, [m.thread_id for m, kind in possible if kind == "mail"])
        notices = select_notices(mails, boxes, muted, is_admin=await store.is_admin(user_id))
        if notices:
            hide = await store.hide_content(user_id)
            badge = inbox_unread(boxes)
            for notice in notices:
                prefix = f"push:mail:{slot}:{notice.kind[0]}:{notice.email_id}"
                pushes.append((prefix, notice_payload(notice, hide=hide, badge=badge)))
        result.notices = len(notices)
    # The pushes are queued in the same transaction as the new state. A crash before it repeats the step.
    result.queued = await store.commit(slot, user_id, changes.state, pushes)
    return result


# ---------------------------------------------------------------- stream loop


class EventStream(Protocol):
    def events(self, key: str) -> AsyncIterator[StreamEvent]: ...


SendNow = Callable[[], Awaitable[object]]


@dataclass
class AccountListener:
    """The stream loop of one personal account."""

    account: JmapAccount
    user_id: int
    client: JmapClient
    stream: EventStream
    store: Store
    health: ListenerHealth
    send_now: SendNow | None = None
    max_stream_age_s: float = MAX_STREAM_AGE_S
    backoff_min_s: float = BACKOFF_MIN_S
    backoff_max_s: float = BACKOFF_MAX_S
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    clock: Callable[[], float] = time.monotonic
    steps: int = field(default=0, init=False)
    _was_open: bool = field(default=False, init=False)

    async def step(self) -> StepResult:
        result = await sync_account(self.client, self.store, self.account, self.user_id)
        self.steps += 1
        if result.queued and self.send_now is not None:
            try:
                await self.send_now()
            except Exception:  # noqa: BLE001 - the maintenance loop sends the rows at its next step.
                log.exception("The push sender failed after a mail step. The worker tries again.")
        return result

    def _concerns(self, event: StreamEvent) -> bool:
        types = event.changed.get(self.account.account_id)
        return bool(types) and bool(WATCHED_TYPES & set(types))

    async def run_stream(self) -> bool:
        """Read one stream until it ends. Return True for a planned end (the age limit).

        The connection is good only after its first step completes with no error. An open stream with a
        step that fails is a fault: the mail server accepts the stream, but the listener cannot read mail.
        The age limit does not depend on stream events. It stops the wait for the next event. It never
        stops a step.
        """
        opened = self.clock()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.max_stream_age_s
        stream = self.stream.events(self.account.key)
        reader = aiter(stream)
        try:
            while True:
                try:
                    async with asyncio.timeout_at(deadline) as limit:
                        event = await anext(reader)
                except StopAsyncIteration:
                    return False
                except TimeoutError:
                    if not limit.expired():
                        raise
                    if not self._was_open:
                        raise MailUnavailable("The mail event stream did not open in time.") from None
                    return True
                if event.kind == "open":
                    await self.step()
                    self._was_open = True
                    await self.health.connected(self.account.slot)
                elif event.kind == "state" and self._concerns(event):
                    await self.step()
                if self._was_open and self.clock() - opened >= self.max_stream_age_s:
                    return True
        finally:
            aclose = getattr(stream, "aclose", None)
            if aclose is not None:
                with contextlib.suppress(Exception):
                    await aclose()

    async def run(self) -> None:
        """Hold the stream of the account. This coroutine ends only when it is cancelled."""
        slot = self.account.slot
        wait = self.backoff_min_s
        while True:
            planned = False
            self._was_open = False
            try:
                planned = await self.run_stream()
                if not planned:
                    await self.health.failed(slot, "The mail server closed the stream.")
            except asyncio.CancelledError:
                raise
            except MailAuthFailed:
                await self._safe(self.health.auth_failed(slot))
            except (MailJmapError, JmapMethodError, JmapProtocolError) as exc:
                # The texts of these errors hold no key, no URL path and no message data.
                await self._safe(self.health.failed(slot, str(exc)))
            except Exception as exc:  # noqa: BLE001 - a fault of one account must not stop the worker.
                log.exception("The mail listener of the account %s failed.", slot)
                await self._safe(self.health.failed(slot, type(exc).__name__))
            if planned:
                wait = self.backoff_min_s
                continue
            if self._was_open:
                # The first step of the last connection was good. Start the wait sequence again.
                wait = self.backoff_min_s
            await self.sleep(wait)
            wait = min(self.backoff_max_s, wait * 2)

    @staticmethod
    async def _safe(call: Awaitable[None]) -> None:
        try:
            await call
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a database fault must not stop the stream loop.
            log.exception("The mail listener cannot write its health state.")


@dataclass
class MailListener:
    """All account loops and the timed health check. The worker runs run() as one task."""

    accounts: Sequence[AccountListener]
    health: ListenerHealth
    health_every_s: float = HEALTH_EVERY_S

    async def _health_loop(self) -> None:
        while True:
            await asyncio.sleep(self.health_every_s)
            try:
                await self.health.check()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the next check runs after the interval.
                log.exception("The health check of the mail listener failed.")

    async def run(self) -> None:
        log.info(
            "The mail listener is on for the accounts: %s.", ", ".join(a.account.slot for a in self.accounts)
        )
        tasks = [asyncio.create_task(a.run(), name=f"mail listener {a.account.slot}") for a in self.accounts]
        tasks.append(asyncio.create_task(self._health_loop(), name="mail listener health"))
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


# ---------------------------------------------------------------- settings


class ListenerConfigError(RuntimeError):
    """A setting of the mail listener is missing or not valid. The text names variables, never values."""


@dataclass(frozen=True)
class ListenerSettings:
    """Validated settings. The repr shows no key."""

    accounts: Mapping[str, JmapAccount] = field(repr=False)
    jmap_url: str = DEFAULT_JMAP_URL


def load_listener_settings(env: Mapping[str, str] | None = None) -> ListenerSettings | None:
    """Return the settings, or None when the listener is off. Raise ListenerConfigError for a bad value."""
    env = os.environ if env is None else env
    try:
        switch = (_read(env, "SCOUT_MAIL_LISTENER") or "off").lower()
        if switch in ("off", "0", "false", "no"):
            return None
        if switch not in ("on", "1", "true", "yes"):
            raise ListenerConfigError("SCOUT_MAIL_LISTENER must be on or off.")
        accounts: dict[str, JmapAccount] = {}
        for slot in PERSONAL_SLOTS:
            key = _read(env, f"MAIL_JMAP_KEY_{slot.upper()}")
            account_id = _read(env, f"MAIL_JMAP_ACCOUNT_{slot.upper()}")
            if not key and not account_id:
                continue
            if not key or not account_id:
                raise ListenerConfigError(
                    f"Set MAIL_JMAP_KEY_{slot.upper()} and MAIL_JMAP_ACCOUNT_{slot.upper()} together."
                )
            try:
                accounts[slot] = JmapAccount(account_id=account_id, key=key, slot=slot)
            except ValueError:
                raise ListenerConfigError(
                    f"MAIL_JMAP_ACCOUNT_{slot.upper()} is not a valid JMAP account ID."
                ) from None
        url = _read(env, "SCOUT_MAIL_INGEST_JMAP_URL") or DEFAULT_JMAP_URL
    except WorkerConfigError as exc:
        raise ListenerConfigError(str(exc)) from None
    if not accounts:
        raise ListenerConfigError(
            "SCOUT_MAIL_LISTENER is on, but MAIL_JMAP_KEY_OWNER and MAIL_JMAP_ACCOUNT_OWNER are missing."
        )
    return ListenerSettings(accounts=accounts, jmap_url=url)


async def build_listener(
    pool: AsyncConnectionPool,
    settings: ListenerSettings,
    send_now: SendNow | None,
    *,
    stream: EventStream | None = None,
    client: JmapClient | None = None,
) -> MailListener | None:
    """Build the listener for each account that has a personal row in ops.mail_accounts."""
    store = PgStore(pool)
    health = ListenerHealth(store)
    stream = stream or JmapEventStream(settings.jmap_url)
    client = client or JmapClient(JmapTransport(settings.jmap_url))
    rows = await store.personal_accounts()
    listeners = []
    for slot, account in settings.accounts.items():
        row = rows.get(slot)
        if row is None:
            log.error(
                "The mail account %s has no row in ops.mail_accounts. It gets no listener. "
                "Run: python -m scout.mail.cli import-keys.",
                slot,
            )
            continue
        user_id, account_id = row
        if account_id != account.account_id:
            log.error(
                "MAIL_JMAP_ACCOUNT_%s in worker.env is not the account ID in ops.mail_accounts. "
                "The account gets no listener.",
                slot.upper(),
            )
            continue
        listeners.append(AccountListener(account, user_id, client, stream, store, health, send_now))
    if not listeners:
        return None
    return MailListener(listeners, health)


async def load_listener(
    pool: AsyncConnectionPool, send_now: SendNow | None, env: Mapping[str, str] | None = None
) -> MailListener | None:
    """Return the listener from the environment. Return None when it is off or its settings are bad.

    A bad setting writes one error line. The worker then runs with no mail listener. Its other jobs run.
    """
    try:
        settings = load_listener_settings(env)
        if settings is None:
            return None
        return await build_listener(pool, settings, send_now)
    except (ListenerConfigError, MailJmapError) as exc:
        log.error("The mail listener is off, because its settings are not valid: %s", exc)
        return None
