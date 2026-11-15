"""Folder policy, keywords, limits and the mail tag of the MCP mail tools (work package M10).

Design subsystem-mail.md section 10.3, controls 3, 4, 5 and 10.

Folder rules:
- The alerts account: only the Inbox can be visible to an AI client. It is visible by default.
- The own account: one folder with the name "House" and no role is visible by default.
- A row in ops.mail_ai_policy changes one folder for one user.
- Junk, Trash, Drafts, Quarantine and Held are never visible. No row changes that.
- The own Inbox is not visible by default. The user can select it.

The mail tag: a send_to_scout call gets the tag "mail" when the same person and the same AI client
read mail in the last MAIL_TAG_HOURS hours. The /mcp endpoint has no session, so this time window is the
"session" of the design.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

MAIL_TOOLS = ("mail_search", "mail_get_thread", "listing_alerts_recent")
SCOPES = ("own", "alerts")
DAILY_CALL_LIMIT = 200
MAIL_TAG = "mail"
MAIL_TAG_HOURS = 24
MAX_KEYWORDS = 20
KEYWORD_MIN = 3
KEYWORD_MAX = 60
HOUSE_NAME = "house"
NEVER_ROLES = frozenset({"junk", "trash", "drafts"})
NEVER_NAMES = frozenset({"quarantine", "held", "junk", "junk mail", "spam", "trash", "deleted items"})

# SQL condition: the person and the client of a send_to_scout call read mail a short time before.
# Parameters: user id, OAuth client row id. The interval is MAIL_TAG_HOURS.
MAIL_READ_SQL = (
    "EXISTS (SELECT 1 FROM ops.mcp_call m WHERE m.user_id = %s AND m.oauth_client_id IS NOT DISTINCT FROM %s"
    " AND m.tool IN ('mail_search', 'mail_get_thread', 'listing_alerts_recent') AND m.status = 'ok'"
    " AND m.at >= now() - interval '24 hours')"
)


@dataclass(frozen=True)
class PolicyRow:
    """One row of ops.mail_ai_policy of one user."""

    account: str
    mailbox_id: str
    ai_visible: bool


def _name(box: dict[str, Any]) -> str:
    name = box.get("name")
    return name.strip().casefold() if isinstance(name, str) else ""


def _role(box: dict[str, Any]) -> str | None:
    role = box.get("role")
    return role if isinstance(role, str) and role else None


def can_be_visible(scope: str, box: dict[str, Any]) -> bool:
    """Return True when the user can make the folder visible to an AI client."""
    if scope == "alerts":
        return _role(box) == "inbox"
    if scope != "own":
        return False
    return _role(box) not in NEVER_ROLES and _name(box) not in NEVER_NAMES


def default_visible(scope: str, box: dict[str, Any]) -> bool:
    """Return the default of one folder: the alerts Inbox and the House folder."""
    if not can_be_visible(scope, box):
        return False
    if scope == "alerts":
        return True
    return _role(box) is None and _name(box) == HOUSE_NAME


def visible_mailboxes(
    scope: str, boxes: Iterable[dict[str, Any]], rows: Iterable[PolicyRow]
) -> list[dict[str, Any]]:
    """Return the folders of one account that the AI tools can read."""
    choice = {r.mailbox_id: r.ai_visible for r in rows if r.account == scope}
    out = []
    for box in boxes:
        if not isinstance(box.get("id"), str) or not can_be_visible(scope, box):
            continue
        if choice.get(box["id"], default_visible(scope, box)):
            out.append(box)
    return out


# ---------------------------------------------------------------- database


async def load_policy(conn: AsyncConnection, user_id: int) -> list[PolicyRow]:
    cur = await conn.execute(
        "SELECT account, mailbox_id, ai_visible FROM ops.mail_ai_policy WHERE user_id = %s", (user_id,)
    )
    return [PolicyRow(r[0], r[1], bool(r[2])) for r in await cur.fetchall()]


async def set_folder(
    conn: AsyncConnection, user_id: int, account: str, mailbox_id: str, visible: bool
) -> None:
    await conn.execute(
        """
        INSERT INTO ops.mail_ai_policy (user_id, account, mailbox_id, ai_visible)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (user_id, account, mailbox_id)
        DO UPDATE SET ai_visible = EXCLUDED.ai_visible, updated_at = now()
        """,
        (user_id, account, mailbox_id, visible),
    )


async def load_keywords(conn: AsyncConnection, user_id: int) -> list[str]:
    cur = await conn.execute(
        "SELECT keyword FROM ops.mail_ai_keyword WHERE user_id = %s ORDER BY keyword", (user_id,)
    )
    return [r[0] for r in await cur.fetchall()]


def clean_keywords(values: Sequence[str]) -> list[str]:
    """Return the keywords in lower case with no duplicate. Raise ValueError for a value that is not valid."""
    out: list[str] = []
    for value in values:
        word = " ".join(str(value).split()).lower()
        if not KEYWORD_MIN <= len(word) <= KEYWORD_MAX:
            raise ValueError(f"A keyword must have {KEYWORD_MIN} to {KEYWORD_MAX} characters.")
        if word not in out:
            out.append(word)
    if len(out) > MAX_KEYWORDS:
        raise ValueError(f"The limit is {MAX_KEYWORDS} keywords.")
    return out


async def replace_keywords(conn: AsyncConnection, user_id: int, values: Sequence[str]) -> list[str]:
    words = clean_keywords(values)
    async with conn.transaction():
        await conn.execute("DELETE FROM ops.mail_ai_keyword WHERE user_id = %s", (user_id,))
        for word in words:
            await conn.execute(
                "INSERT INTO ops.mail_ai_keyword (user_id, keyword) VALUES (%s, %s)", (user_id, word)
            )
    return sorted(words)


async def alert_senders(conn: AsyncConnection) -> list[tuple[str, bool]]:
    """Return the (domain, match_subdomains) rows of ops.mail_alert_sender."""
    cur = await conn.execute("SELECT domain, match_subdomains FROM ops.mail_alert_sender")
    return [(str(r[0]).lower(), bool(r[1])) for r in await cur.fetchall()]


def sender_allowed(domain: str | None, allowed: Iterable[tuple[str, bool]]) -> bool:
    """Return True when the sender domain is in the alert sender list."""
    if not domain:
        return False
    for name, subdomains in allowed:
        if domain == name or (subdomains and domain.endswith("." + name)):
            return True
    return False


async def calls_today(conn: AsyncConnection, user_id: int) -> int:
    """Return the count of mail tool calls of the person in the last 24 hours that read the mail server."""
    cur = await conn.execute(
        "SELECT count(*) FROM ops.mcp_call WHERE user_id = %s AND tool = ANY(%s)"
        " AND status IN ('ok', 'error') AND at >= now() - interval '24 hours'",
        (user_id, list(MAIL_TOOLS)),
    )
    row = await cur.fetchone()
    return int(row[0]) if row else 0
