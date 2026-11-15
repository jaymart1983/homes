"""M3 live check against a real Stalwart server. scout/ops/ci/mail-ingest-live.sh runs this file.

The file runs in the app image on a private Docker network. It is not a pytest module.
Usage: python ingest_live_check.py KEY_FILE
Environment: SCOUT_MAIL_INGEST_JMAP_URL, SCOUT_MAIL_SMTP_HOST, LIVE_PG_HOST, LIVE_PG_PASSWORD.

Steps:
1. Apply the Scout migrations to the test database. Connect as scout_worker.
2. Put test messages into an in-memory store (the R2 side). The set follows test T1 of the design:
   a normal message, a null sender, a plus address, 8-bit bytes with dot lines, an 18 MiB message,
   an alias, a sender with the local domain, a recipient that does not exist, and a forged alert.
3. Run scout.mail.ingest.run_ingest() with the real SMTP delivery and the real JMAP mailbox.
4. Check each message in the mailboxes through JMAP. Check the dedupe rule after a forced stop.
The output holds no key. The last line is "LIVE PASS" or the script exits with 1.
"""

from __future__ import annotations

import asyncio
import os
import re
import secrets
import sys
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg_pool import AsyncConnectionPool

from scout.egress.mail_jmap import JmapTransport
from scout.egress.mail_smtp import SmtpDelivery
from scout.mail.cli import parse_key_file
from scout.mail.ingest import IngestConfig, JmapMailbox, run_ingest
from scout.mail.jmap import JmapAccount, JmapClient, ref
from scout.mail.r2 import ObjectInfo, StoredObject

MIGRATIONS = Path(__file__).resolve().parents[2] / "db" / "migrations"
CF_PASS = (
    "mx.cloudflare.net; dkim=none; dmarc=pass header.from=example.org; spf=pass smtp.mailfrom=example.org"
)


class Kill(BaseException):
    """A forced stop of the worker process."""


def check(condition: bool, text: str) -> None:
    if not condition:
        print(f"LIVE FAIL: {text}", flush=True)
        sys.exit(1)
    print(f"LIVE PASS: {text}", flush=True)


class MemoryStore:
    """The R2 side of the run. It holds the objects in memory."""

    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, dict[str, str]]] = {}

    def put(self, n: int, data: bytes, *, mail_from: str, rcpt_to: str) -> str:
        key = f"inbound/20261114T18{n:02d}00000Z-{n:032x}.eml"
        self.objects[key] = (data, {"mail-from": mail_from, "rcpt-to": rcpt_to, "raw-size": str(len(data))})
        return key

    async def list_objects(self) -> list[ObjectInfo]:
        return [ObjectInfo(key, len(data)) for key, (data, _) in sorted(self.objects.items())]

    async def get(self, key: str) -> StoredObject | None:
        if key not in self.objects:
            return None
        data, meta = self.objects[key]
        return StoredObject(key, data, meta)

    async def delete(self, key: str) -> None:
        self.objects.pop(key, None)


def message(
    n: int, to: str, sender: str = "pat@example.org", body: bytes = b"Hello from the live check.\r\n"
) -> bytes:
    head = (
        f"Authentication-Results: {CF_PASS}\r\n"
        "X-Scout-Edge: spf=pass; dkim=pass; dmarc=pass; alert=allowed\r\n"
        f"From: Pat Sender <{sender}>\r\nTo: {to}\r\nSubject: live {n}\r\n"
        "Date: Sat, 14 Nov 2026 18:00:00 -0700\r\n"
        f"Message-ID: <m3-live-{n}@example.org>\r\nMIME-Version: 1.0\r\n"
        "Content-Type: text/plain; charset=utf-8\r\nContent-Transfer-Encoding: 8bit\r\n\r\n"
    )
    return head.encode() + body


def apply_migrations(dsn: str) -> None:
    for path in sorted(MIGRATIONS.glob("*.sql")):
        match = re.search(r"--\s*migrate:up\b(.*?)(?:--\s*migrate:down\b|\Z)", path.read_text("utf-8"), re.S)
        assert match is not None
        with psycopg.connect(dsn) as conn:
            conn.execute(match.group(1))  # type: ignore[arg-type]


async def mailbox_view(
    client: JmapClient, accounts: dict[str, JmapAccount]
) -> dict[str, list[tuple[str, str, str]]]:
    """Return {R2 key: [(slot, mailbox name, X-Scout-Edge value)]} for each message of each account."""
    found: dict[str, list[tuple[str, str, str]]] = {}
    for slot, account in accounts.items():
        boxes, _, got = await client.call(
            account,
            [
                ("Mailbox/get", {"ids": None, "properties": ["name", "role"]}),
                ("Email/query", {"limit": 500}),
                (
                    "Email/get",
                    {
                        "#ids": ref(1, "Email/query", "/ids"),
                        "properties": [
                            "mailboxIds",
                            "header:X-Scout-R2-Key:asText",
                            "header:X-Scout-Edge:asText:all",
                        ],
                    },
                ),
            ],
        )
        names = {b["id"]: b.get("role") or b["name"] for b in boxes["list"]}
        for item in got["list"]:
            key = (item.get("header:X-Scout-R2-Key:asText") or "").strip()
            edge = "|".join(v.strip() for v in item.get("header:X-Scout-Edge:asText:all") or [])
            for box in item["mailboxIds"]:
                found.setdefault(key, []).append((slot, names[box], edge))
    return found


async def main(key_file: str) -> None:
    pg_host = os.environ["LIVE_PG_HOST"]
    superuser = f"host={pg_host} dbname=scoutguide user=postgres password={os.environ['LIVE_PG_PASSWORD']}"
    apply_migrations(superuser)
    worker_password = "live-" + secrets.token_hex(12)
    with psycopg.connect(superuser, autocommit=True) as conn:
        conn.execute(
            sql.SQL("ALTER ROLE scout_worker LOGIN PASSWORD {}").format(sql.Literal(worker_password))
        )
        conn.execute("INSERT INTO ops.mail_alert_sender (domain) VALUES ('portal.example')")
    check(True, "the Scout migrations apply, with 0740_m3_mail_ingest.sql")

    slots = parse_key_file(Path(key_file).read_text("utf-8"))
    accounts = {s: JmapAccount(account_id=k.account_id, key=k.key, slot=s) for s, k in slots.items()}
    client = JmapClient(JmapTransport(os.environ["SCOUT_MAIL_INGEST_JMAP_URL"]))
    mailbox = JmapMailbox(client, accounts)
    smtp = SmtpDelivery(os.environ["SCOUT_MAIL_SMTP_HOST"], 25)
    store = MemoryStore()

    big = (b"A" * 76 + b"\r\n") * (18 * 1024 * 1024 // 78)
    eight_bit = "Café ☃\r\n.one dot\r\n..two dots\r\n.\r\nafter the dot line\r\n".encode()
    keys = {
        "plain": store.put(
            1, message(1, "owner@scoutguide.net"), mail_from="pat@example.org", rcpt_to="owner@scoutguide.net"
        ),
        "null": store.put(
            2, message(2, "wife@scoutguide.net"), mail_from="<>", rcpt_to="wife@scoutguide.net"
        ),
        "plus": store.put(
            3,
            message(3, "owner+tag@scoutguide.net"),
            mail_from="pat@example.org",
            rcpt_to="Owner+Tag@scoutguide.net",
        ),
        "8bit": store.put(
            4,
            message(4, "owner@scoutguide.net", body=eight_bit),
            mail_from="pat@example.org",
            rcpt_to="owner@scoutguide.net",
        ),
        "big": store.put(
            5,
            message(5, "owner@scoutguide.net", body=big),
            mail_from="pat@example.org",
            rcpt_to="owner@scoutguide.net",
        ),
        "alias": store.put(
            6,
            message(6, "postmaster@scoutguide.net"),
            mail_from="pat@example.org",
            rcpt_to="postmaster@scoutguide.net",
        ),
        "local": store.put(
            7,
            message(7, "wife@scoutguide.net", sender="owner@scoutguide.net"),
            mail_from="owner@scoutguide.net",
            rcpt_to="wife@scoutguide.net",
        ),
        "unknown": store.put(
            8,
            message(8, "nobody@scoutguide.net"),
            mail_from="pat@example.org",
            rcpt_to="nobody@scoutguide.net",
        ),
        "alert": store.put(
            9,
            message(9, "alerts@scoutguide.net", sender="x@evil.example"),
            mail_from="x@evil.example",
            rcpt_to="alerts@scoutguide.net",
        ),
    }
    conninfo = f"host={pg_host} dbname=scoutguide user=scout_worker password={worker_password}"
    async with AsyncConnectionPool(
        conninfo, min_size=1, max_size=3, kwargs={"autocommit": True}, open=False
    ) as pool:
        first = await run_ingest(pool, store, smtp, mailbox)
        print("run 1:", first.as_dict(), flush=True)
        async with pool.connection() as conn:
            cur = await conn.execute(
                "SELECT r2_key, status, delivery, last_error FROM ops.mail_ingest ORDER BY r2_key"
            )
            rows = {r[0]: r[1:] for r in await cur.fetchall()}
        for name, key in keys.items():
            print(f"  {name}: {rows.get(key)}", flush=True)
        check(first.error is None and first.failed == 0, "run 1 ends with no error")
        check(
            first.delivered == 8,
            "8 messages get SMTP 250 (null sender, plus address, 8-bit, 18 MiB, alias, local sender, alert)",
        )
        check(
            first.held == 1 and rows[keys["unknown"]][0] == "held",
            "the unknown recipient gets a 5xx reply and goes to Held",
        )
        check(store.objects == {}, "no object remains after run 1")

        view: dict[str, list[tuple[str, str, str]]] = {}
        for _ in range(60):
            view = await mailbox_view(client, accounts)
            if all(key in view for key in keys.values()):
                break
            await asyncio.sleep(1)
        for name, key in keys.items():
            print(f"  {name}: {view.get(key)}", flush=True)
        check(
            all(len(view.get(key, [])) == 1 for key in keys.values()),
            "each message is in exactly one mailbox",
        )
        where = {name: view[key][0][0] for name, key in keys.items()}
        check(
            where
            == {
                "plain": "owner",
                "null": "wife",
                "plus": "owner",
                "8bit": "owner",
                "big": "owner",
                "alias": "owner",
                "local": "wife",
                "unknown": "owner",
                "alert": "alerts",
            },
            "each message is in the correct account (the plus address and the alias reach the owner)",
        )
        check(
            view[keys["unknown"]][0][1] == "Held", "the refused message is in the mailbox Held of the owner"
        )
        edges = {name: view[key][0][2] for name, key in keys.items()}
        check(
            all(
                "|" not in e and e.startswith("spf=pass; dkim=none; dmarc=pass; alert=")
                for e in edges.values()
            ),
            "each message has exactly one X-Scout-Edge header with the Cloudflare results. No forged header",
        )
        check(
            edges["alert"].endswith("alert=quarantine") and edges["plain"].endswith("alert=none"),
            "the forged alert has alert=quarantine",
        )
        for key in keys.values():
            check_found = await mailbox.find_by_key(key, datetime(2026, 1, 1, tzinfo=UTC))
            if not check_found:
                check(False, "the dedupe check finds each delivered message")
        check(True, "the dedupe check finds each delivered message, the Held import included")
        check(
            not await mailbox.find_by_key(keys["plain"][:-5] + "f.eml", datetime(2026, 1, 1, tzinfo=UTC)),
            "the dedupe check does not find an unknown key",
        )

        second = await run_ingest(pool, store, smtp, mailbox)
        check(second.delivered == 0 and second.listed == 0, "run 2 delivers nothing")

        # A forced stop after the SMTP 250 reply and before the status write.
        crash_key = store.put(
            10,
            message(10, "owner@scoutguide.net"),
            mail_from="pat@example.org",
            rcpt_to="owner@scoutguide.net",
        )

        async def hook(point: str, key: str) -> None:
            if point == "after_delivery":
                raise Kill

        try:
            await run_ingest(pool, store, smtp, mailbox, hook=hook)
        except Kill:
            pass
        async with pool.connection() as conn:
            cur = await conn.execute("SELECT status FROM ops.mail_ingest WHERE r2_key = %s", (crash_key,))
            status = (await cur.fetchone() or [None])[0]
        check(
            status == "delivering" and crash_key in store.objects,
            "after the forced stop the row says delivering and the object exists",
        )
        third = None
        # The mail server files an accepted message in a short time. Production waits 90 seconds.
        await asyncio.sleep(5)
        for _ in range(30):
            await asyncio.sleep(1)
            third = await run_ingest(pool, store, smtp, mailbox, config=IngestConfig(dedupe_grace_s=0.0))
            if third.found or third.delivered:
                break
        assert third is not None
        print("run after the stop:", third.as_dict(), flush=True)
        await asyncio.sleep(3)
        view = await mailbox_view(client, accounts)
        check(
            third.found == 1 and third.delivered == 0 and len(view.get(crash_key, [])) == 1,
            "the next run finds the message. 0 duplicates",
        )
        check(store.objects == {}, "no object remains")
    print("LIVE PASS", flush=True)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
