"""The alert mail connector (work package M9, design subsystem-mail.md section 10.1, function 1).

The connector reads the Inbox of the shared alerts account through JMAP with the worker key of that
account. It parses each new portal alert message and writes the result.

Rules:
1. The connector reads only messages in the Inbox that have exactly one X-Scout-Edge header with
   alert=allowed. The ingest job writes that header only for an allowed portal sender with a DMARC pass.
   Thus the connector never reads the Quarantine folder, and a forged alert gives no row.
2. The connector calls only JMAP read methods. It does not change, move or delete a message.
3. The connector never opens a link of a message. It has no client for a web request.
4. A listing of a message gives one core.mail_alert_item row. A message with no readable listing gives
   one row with parse_failed.
5. A match by property ID or by normalized address writes one core.listing_event row of kind alert and
   one core.mail_link row of kind auto. The connector never changes core.listing. The event has no value
   in its price column. The price of the alert is in detail.price.
6. A message with a row in core.mail_alert_item is done. A second run adds no row for it.
7. The run keeps the JMAP Email state in ops.mail_alert_state. The next run asks for the changes after
   that state (Email/changes). With no usable state, the run reads the Inbox list (Email/query).
8. One run is active at a time (advisory lock).
9. An error for one message does not stop the run. The rows of that message roll back. The run writes
   one parse_failed row with the reason "error" for it, records the error class in
   ops.mail_alert_state.last_error and continues with the next message. Thus the next run does not read
   the message again.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from scout.connectors.alert_mail_parsers import (
    MAX_BODY_CHARS,
    AlertItem,
    AlertMessage,
    ParseResult,
    clean_text,
    parse_alert,
)
from scout.connectors.zillow.address import address_key
from scout.mail.jmap import JmapAccount, JmapClient, JmapMethodError, is_id

log = logging.getLogger("scout.connectors.alert_mail")

SOURCE_SLUG = "alert-mail"
ACTOR = "connector:alert-mail"
EDGE_PROP = "header:X-Scout-Edge:asText:all"
ALLOWED_MARK = "alert=allowed"
# Advisory lock of the run: pg_try_advisory_lock(LOCK_NS, LOCK_ID). The text "SMAL" in ASCII.
LOCK_NS = 0x534D414C
LOCK_ID = 1
QUERY_PAGE = 200
MAX_SCAN = 50_000
MAX_CHANGES = 500
LIGHT_CHUNK = 200
BODY_CHUNK = 5
MAX_MESSAGES = 200
MAX_SUBJECT_CHARS = 200
MAX_MESSAGE_ID_CHARS = 998
LIGHT_PROPS = ["id", "mailboxIds", EDGE_PROP]
FULL_PROPS = [
    "id",
    "threadId",
    "mailboxIds",
    "messageId",
    "from",
    "subject",
    "receivedAt",
    EDGE_PROP,
    "htmlBody",
    "textBody",
    "bodyValues",
]


@dataclass
class AlertRunResult:
    """Counts of one run."""

    candidates: int = 0  # Message IDs from the change list or from the Inbox list.
    skipped: int = 0  # Not in the Inbox, or no allowed verdict.
    messages: int = 0  # Messages that this run parsed.
    items: int = 0  # Listing rows that this run wrote.
    matched: int = 0
    parse_failed: int = 0
    message_errors: int = 0  # Messages that caused an error. Each one has a parse_failed row.
    full_scan: bool = False
    state_saved: bool = False
    locked_out: bool = False
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


# ------------------------------------------------------------------------------------------ JMAP read


def _allowed(email: dict[str, Any], inbox_id: str) -> bool:
    """Return True when the message is in the Inbox and has exactly one verdict header with alert=allowed."""
    boxes = email.get("mailboxIds")
    if not isinstance(boxes, dict) or not boxes.get(inbox_id):
        return False
    values = email.get(EDGE_PROP)
    if not isinstance(values, list) or len(values) != 1 or not isinstance(values[0], str):
        return False
    parts = [part.strip().lower() for part in values[0].split(";")]
    return ALLOWED_MARK in parts


async def _inbox_id(client: JmapClient, account: JmapAccount) -> str:
    (got,) = await client.call(account, [("Mailbox/get", {"ids": None, "properties": ["name", "role"]})])
    for box in got.get("list") or []:
        if isinstance(box, dict) and box.get("role") == "inbox" and is_id(box.get("id")):
            return str(box["id"])
    raise RuntimeError("The alerts account has no Inbox.")


async def _changed_ids(client: JmapClient, account: JmapAccount, state: str) -> tuple[list[str], str] | None:
    """Return the IDs of each new or changed message after the state, and the new state.

    Return None when the server cannot calculate the changes. The caller then reads the Inbox list.
    """
    ids: dict[str, None] = {}
    for _ in range(MAX_SCAN // MAX_CHANGES):
        try:
            (got,) = await client.call(
                account, [("Email/changes", {"sinceState": state, "maxChanges": MAX_CHANGES})]
            )
        except JmapMethodError as exc:
            if exc.error_type == "cannotCalculateChanges":
                return None
            raise
        for name in ("created", "updated"):
            ids.update((i, None) for i in got.get(name) or [] if is_id(i))
        new_state = got.get("newState")
        if not isinstance(new_state, str) or not new_state:
            raise RuntimeError("The mail server gave no new Email state.")
        state = new_state
        if not got.get("hasMoreChanges"):
            return list(ids), state
    return None


async def _inbox_ids(client: JmapClient, account: JmapAccount, inbox_id: str) -> tuple[list[str], str]:
    """Return the ID of each message in the Inbox, oldest first, and the Email state before the list."""
    (got,) = await client.call(account, [("Email/get", {"ids": [], "properties": ["id"]})])
    state = got.get("state")
    if not isinstance(state, str) or not state:
        raise RuntimeError("The mail server gave no Email state.")
    ids: list[str] = []
    while len(ids) < MAX_SCAN:
        (page,) = await client.call(
            account,
            [
                (
                    "Email/query",
                    {
                        "filter": {"inMailbox": inbox_id},
                        "sort": [{"property": "receivedAt", "isAscending": True}],
                        "position": len(ids),
                        "limit": QUERY_PAGE,
                    },
                )
            ],
        )
        got_ids = [i for i in page.get("ids") or [] if is_id(i)]
        ids.extend(got_ids)
        if len(page.get("ids") or []) < QUERY_PAGE:
            break
    return list(dict.fromkeys(ids)), state


async def _get(
    client: JmapClient, account: JmapAccount, ids: Sequence[str], *, bodies: bool
) -> list[dict[str, Any]]:
    args: dict[str, Any] = {"ids": list(ids), "properties": FULL_PROPS if bodies else LIGHT_PROPS}
    if bodies:
        args.update(
            bodyProperties=["partId", "type"],
            fetchHTMLBodyValues=True,
            fetchTextBodyValues=True,
            maxBodyValueBytes=MAX_BODY_CHARS,
        )
    (got,) = await client.call(account, [("Email/get", args)])
    return [e for e in got.get("list") or [] if isinstance(e, dict) and is_id(e.get("id"))]


def _body(email: dict[str, Any], part_list: str, mime: str) -> str | None:
    values = email.get("bodyValues")
    if not isinstance(values, dict):
        return None
    for part in email.get(part_list) or []:
        if isinstance(part, dict) and part.get("type") == mime:
            value = (values.get(part.get("partId")) or {}).get("value")
            if isinstance(value, str):
                return value
    return None


def _from_domain(email: dict[str, Any]) -> str | None:
    """Return the domain of the From address. Return None when the message does not have exactly one."""
    senders = email.get("from")
    if not isinstance(senders, list) or len(senders) != 1 or not isinstance(senders[0], dict):
        return None
    address = senders[0].get("email")
    if not isinstance(address, str) or address.count("@") != 1:
        return None
    domain = address.rsplit("@", 1)[1].strip().lower().rstrip(".")
    return domain[:253] or None


def _received_at(email: dict[str, Any]) -> datetime:
    value = email.get("receivedAt")
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(UTC)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _message_id(email: dict[str, Any]) -> str | None:
    value = email.get("messageId")
    if isinstance(value, list) and value and isinstance(value[0], str):
        return clean_text(value[0], MAX_MESSAGE_ID_CHARS) or None
    return None


# ------------------------------------------------------------------------------------------ match


async def match_listing(conn: AsyncConnection, item: AlertItem) -> tuple[str, int | None, str | None]:
    """Return (match status, listing id, match method) for one alert item.

    1. The property ID from the link, when core.listing_external_id has it.
    2. The normalized address: the same ZIP code, street and unit. Exactly one listing must have it.
    """
    if item.external_scheme and item.external_id:
        cur = await conn.execute(
            "SELECT listing_id FROM core.listing_external_id WHERE scheme = %s AND external_id = %s",
            (item.external_scheme, item.external_id),
        )
        row = await cur.fetchone()
        if row:
            return "matched", int(row[0]), "external_id"
    want = address_key(item.street, item.unit, item.postal_code)
    if not want.house_number or not want.postal_code:
        return "unmatched", None, None
    # The filter needs a character that is not a digit after the house number. Thus the number 12 does
    # not select 120 or 1234. The query has no row limit: a limit can hide the correct listing or the
    # second listing of an ambiguous address.
    cur = await conn.execute(
        """
        SELECT id, address_line, unit, postal_code
          FROM core.listing
         WHERE left(postal_code, 5) = %s AND address_line ~* %s
         ORDER BY id
        """,
        (want.postal_code, r"^\s*" + re.escape(want.house_number) + r"([^0-9]|$)"),
    )
    found = [
        int(row[0]) for row in await cur.fetchall() if address_key(row[1], row[2], row[3]).key == want.key
    ]
    if len(found) == 1:
        return "matched", found[0], "address"
    return ("ambiguous" if found else "unmatched"), None, None


# ------------------------------------------------------------------------------------------ write


_INSERT_ITEM = """
INSERT INTO core.mail_alert_item
  (email_id, item_index, thread_id, message_id, received_at, sender_domain, portal, parser, parse_status,
   fail_reason, event_type, address_text, city, state, postal_code, price, beds, baths, sqft,
   external_scheme, external_id, match_status, match_method, listing_id)
VALUES (%(email_id)s, %(item_index)s, %(thread_id)s, %(message_id)s, %(received_at)s, %(sender_domain)s,
        %(portal)s, %(parser)s, %(parse_status)s, %(fail_reason)s, %(event_type)s, %(address_text)s,
        %(city)s, %(state)s, %(postal_code)s, %(price)s, %(beds)s, %(baths)s, %(sqft)s,
        %(external_scheme)s, %(external_id)s, %(match_status)s, %(match_method)s, %(listing_id)s)
RETURNING id
"""


async def _write_message(
    conn: AsyncConnection,
    email: dict[str, Any],
    result: ParseResult,
    domain: str | None,
    counts: AlertRunResult,
) -> None:
    """Write the rows of one message in one transaction. Do nothing when the message has rows already."""
    email_id = str(email["id"])
    thread_id = email.get("threadId")
    if not is_id(thread_id):
        raise RuntimeError("A message of the alerts account has no valid thread ID.")
    base = {
        "email_id": email_id,
        "thread_id": thread_id,
        "message_id": _message_id(email),
        "received_at": _received_at(email),
        "sender_domain": domain,
        "portal": result.portal,
        "parser": result.parser,
    }
    empty = dict.fromkeys(
        (
            "fail_reason",
            "event_type",
            "address_text",
            "city",
            "state",
            "postal_code",
            "price",
            "beds",
            "baths",
            "sqft",
            "external_scheme",
            "external_id",
            "match_method",
            "listing_id",
        )
    )
    async with conn.transaction():
        cur = await conn.execute(
            "SELECT 1 FROM core.mail_alert_item WHERE email_id = %s LIMIT 1", (email_id,)
        )
        if await cur.fetchone():
            return
        counts.messages += 1
        if not result.items:
            await conn.execute(
                _INSERT_ITEM,
                {
                    **base,
                    **empty,
                    "item_index": 0,
                    "parse_status": "parse_failed",
                    "fail_reason": result.fail_reason or "no_listing_found",
                    "match_status": "none",
                },
            )
            counts.parse_failed += 1
            return
        subject = clean_text(str(email.get("subject") or ""), MAX_SUBJECT_CHARS) or None
        for index, item in enumerate(result.items):
            status, listing_id, method = await match_listing(conn, item)
            cur = await conn.execute(
                _INSERT_ITEM,
                {
                    **base,
                    **empty,
                    "item_index": index,
                    "parse_status": item.parse_status,
                    "event_type": item.event_type,
                    "address_text": item.address_text,
                    "city": item.city,
                    "state": item.state,
                    "postal_code": item.postal_code,
                    "price": item.price,
                    "beds": item.beds,
                    "baths": item.baths,
                    "sqft": item.sqft,
                    "external_scheme": item.external_scheme,
                    "external_id": item.external_id,
                    "match_status": status,
                    "match_method": method,
                    "listing_id": listing_id,
                },
            )
            row = await cur.fetchone()
            assert row is not None
            counts.items += 1
            if listing_id is None:
                continue
            counts.matched += 1
            # The event holds only typed values. It holds no free text of the message.
            # The price column stays empty: the market statistics (scout.core.compare) read the price
            # column of each event as the price of the listing. A price from mail is only in detail.
            cur = await conn.execute(
                """
                INSERT INTO core.listing_event (listing_id, at, kind, price, detail, source_id)
                VALUES (%s, %s, 'alert', NULL, %s, (SELECT id FROM core.source WHERE slug = %s))
                RETURNING id
                """,
                (
                    listing_id,
                    base["received_at"],
                    Jsonb(
                        {
                            "portal": result.portal,
                            "event_type": item.event_type,
                            "alert_item_id": row[0],
                            "price": item.price,
                        }
                    ),
                    SOURCE_SLUG,
                ),
            )
            event = await cur.fetchone()
            assert event is not None
            await conn.execute(
                "UPDATE core.mail_alert_item SET listing_event_id = %s WHERE id = %s", (event[0], row[0])
            )
            await conn.execute(
                """
                INSERT INTO core.mail_link
                  (scope, user_id, thread_id, message_id, entity_type, entity_id, kind, subject, created_by)
                VALUES ('alerts', NULL, %s, %s, 'listing', %s, 'auto', %s, %s)
                ON CONFLICT DO NOTHING
                """,
                (thread_id, base["message_id"], listing_id, subject, ACTOR),
            )


async def _write_error_row(
    conn: AsyncConnection,
    email: dict[str, Any],
    result: ParseResult | None,
    domain: str | None,
    counts: AlertRunResult,
) -> None:
    """Write one parse_failed row with the reason "error" for a message that caused an error."""
    email_id = str(email["id"])
    thread_id = email.get("threadId")
    if not is_id(thread_id):
        raise RuntimeError("A message of the alerts account has no valid thread ID.")
    async with conn.transaction():
        cur = await conn.execute(
            "SELECT 1 FROM core.mail_alert_item WHERE email_id = %s LIMIT 1", (email_id,)
        )
        if await cur.fetchone():
            return
        await conn.execute(
            """
            INSERT INTO core.mail_alert_item
              (email_id, item_index, thread_id, received_at, sender_domain, portal, parser, parse_status,
               fail_reason, match_status)
            VALUES (%s, 0, %s, %s, %s, %s, %s, 'parse_failed', 'error', 'none')
            """,
            (
                email_id,
                thread_id,
                _received_at(email),
                domain,
                result.portal if result else None,
                result.parser if result else None,
            ),
        )
        counts.messages += 1
        counts.parse_failed += 1


def parse_email(email: dict[str, Any]) -> tuple[ParseResult, str | None]:
    """Parse one JMAP Email object. Return the result and the From domain."""
    domain = _from_domain(email)
    if domain is None:
        return ParseResult(None, None, (), "bad_sender"), None
    message = AlertMessage(
        from_domain=domain,
        subject=str(email.get("subject") or ""),
        html=_body(email, "htmlBody", "text/html"),
        text=_body(email, "textBody", "text/plain"),
    )
    return parse_alert(message), domain


# ------------------------------------------------------------------------------------------ run


async def _set_state(conn: AsyncConnection, *, state: str | None, error: str | None) -> None:
    await conn.execute(
        """
        UPDATE ops.mail_alert_state
           SET email_state = COALESCE(%(state)s, email_state),
               last_run_at = now(),
               last_ok_at = CASE WHEN %(error)s::text IS NULL THEN now() ELSE last_ok_at END,
               last_error = %(error)s,
               updated_at = now()
        """,
        {"state": state, "error": error},
    )


async def _run_locked(
    conn: AsyncConnection,
    client: JmapClient,
    account: JmapAccount,
    counts: AlertRunResult,
    max_messages: int,
    chunk: int,
) -> str | None:
    """Do one run. Return the Email state to save, or None when the run did not handle each message."""
    inbox_id = await _inbox_id(client, account)
    cur = await conn.execute("SELECT email_state FROM ops.mail_alert_state")
    row = await cur.fetchone()
    stored = row[0] if row else None
    changed = await _changed_ids(client, account, stored) if stored else None
    if changed is None:
        counts.full_scan = True
        ids, new_state = await _inbox_ids(client, account, inbox_id)
    else:
        ids, new_state = changed
    counts.candidates = len(ids)
    if ids:
        cur = await conn.execute(
            "SELECT DISTINCT email_id FROM core.mail_alert_item WHERE email_id = ANY(%s)", (ids,)
        )
        done = {r[0] for r in await cur.fetchall()}
        ids = [i for i in ids if i not in done]
    # Step 1: read the folder and the verdict header only. The body of another message is never read.
    wanted: list[str] = []
    for start in range(0, len(ids), LIGHT_CHUNK):
        part = ids[start : start + LIGHT_CHUNK]
        allowed = {e["id"] for e in await _get(client, account, part, bodies=False) if _allowed(e, inbox_id)}
        counts.skipped += len(part) - len(allowed)
        wanted.extend(i for i in part if i in allowed)
    complete = len(wanted) <= max_messages
    wanted = wanted[:max_messages]
    # Step 2: read and parse the allowed messages. An error for one message does not stop the run.
    for start in range(0, len(wanted), chunk):
        for email in await _get(client, account, wanted[start : start + chunk], bodies=True):
            if not _allowed(email, inbox_id):
                counts.skipped += 1  # The message moved after step 1.
                continue
            result: ParseResult | None = None
            domain: str | None = None
            before = (counts.messages, counts.items, counts.matched, counts.parse_failed)
            try:
                result, domain = parse_email(email)
                await _write_message(conn, email, result, domain, counts)
            except Exception as exc:  # noqa: BLE001 - one bad message must not stop each later run.
                # The transaction of _write_message removed the rows of this message.
                counts.messages, counts.items, counts.matched, counts.parse_failed = before
                counts.message_errors += 1
                # The text holds the error class only. An error text can repeat text of the message.
                name = type(exc).__name__
                counts.error = counts.error or f"{name} for one message"[:200]
                log.error("The alert parser failed for the message %s: %s", email["id"], name)
                try:
                    await _write_error_row(conn, email, result, domain, counts)
                except Exception as second:  # noqa: BLE001
                    # The message has no row. The state stays, so the next run reads the message again.
                    complete = False
                    log.error(
                        "The alert parser wrote no row for the message %s: %s",
                        email["id"],
                        type(second).__name__,
                    )
    return new_state if complete else None


async def run_alert_mail(
    pool: AsyncConnectionPool,
    client: JmapClient,
    account: JmapAccount,
    *,
    max_messages: int = MAX_MESSAGES,
    chunk: int = BODY_CHUNK,
) -> AlertRunResult:
    """Run one pass of the alert parser on the alerts account. Return the counts.

    A second run at the same time returns locked_out. An error of the mail server or of the database
    stops the run. The state stays, so the next run does the same work again and skips each message
    that has rows. An error for one message does not stop the run (rule 9 of the module text). The run
    then saves the state, and last_error names the error class.
    """
    counts = AlertRunResult()
    async with pool.connection() as conn:
        await conn.set_autocommit(True)
        cur = await conn.execute("SELECT pg_try_advisory_lock(%s, %s)", (LOCK_NS, LOCK_ID))
        row = await cur.fetchone()
        if not row or not row[0]:
            log.info("Another alert parser run is active. This run stops.")
            counts.locked_out = True
            return counts
        try:
            try:
                state = await _run_locked(conn, client, account, counts, max(1, max_messages), max(1, chunk))
            except Exception as exc:  # noqa: BLE001 - the run records each failure and stops.
                # The text holds the error class only. A server text can repeat request data.
                text = type(exc).__name__
                if isinstance(exc, JmapMethodError):
                    text = f"JmapMethodError: {exc.method} {exc.error_type}"[:200]
                counts.error = text
                log.error("The alert parser run failed: %s", text)
                await _set_state(conn, state=None, error=text)
                return counts
            # counts.error has a value when one message or more caused an error.
            await _set_state(conn, state=state, error=counts.error)
            counts.state_saved = state is not None
        finally:
            # A broken connection released the lock already. Then this statement fails, and that is correct.
            try:
                await conn.execute("SELECT pg_advisory_unlock(%s, %s)", (LOCK_NS, LOCK_ID))
            except Exception:  # noqa: BLE001
                log.warning("The advisory lock of the alert parser run was not released by a statement.")
    if counts.messages or counts.skipped or counts.message_errors:
        log.info(
            "Alert parser run: %s messages, %s listings, %s matched, %s with no listing, %s skipped, "
            "%s with an error.",
            counts.messages,
            counts.items,
            counts.matched,
            counts.parse_failed,
            counts.skipped,
            counts.message_errors,
        )
    return counts
