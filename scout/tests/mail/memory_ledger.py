"""In-memory send ledger for the M7a unit tests. It follows the rules of scout.mail.outbox.PgSendLedger.

tests/app/test_m7a_mail_send_db.py runs the same cases against the SQL ledger.
"""

from __future__ import annotations

import asyncio
import itertools
from typing import Any

from scout.mail.compose import Claim


class MemorySendLedger:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], dict[str, Any]] = {}
        self.clock = 0.0
        self._ids = itertools.count(1)
        self._lock = asyncio.Lock()

    def _by_id(self, claim_id: int) -> dict[str, Any]:
        return next(r for r in self.rows.values() if r["id"] == claim_id)

    def by_draft(self, draft_id: str) -> dict[str, Any]:
        """Return the one row of the draft ID."""
        (row,) = [r for r in self.rows.values() if r["draft_id"] == draft_id]
        return row

    async def state(self, slot: str, key: str | None) -> str | None:
        row = self.rows.get((slot, key))
        return row["status"] if row else None

    async def claim(
        self,
        user_id: int,
        slot: str,
        key: str,
        draft_id: str,
        recipients: int,
        size: int,
        *,
        daily_limit: int,
        stale_s: float,
    ) -> Claim:
        # Give the other tasks a turn first. Then the two fast requests of a test reach this point together.
        await asyncio.sleep(0)
        async with self._lock:
            row = self.rows.get((slot, key))
            if row is not None and row["status"] == "sent":
                return Claim("sent", row["id"])
            if row is not None and row["status"] == "retired":
                return Claim("retired", row["id"])
            if row is not None and row["status"] == "sending":
                if self.clock - row["claimed_at"] < stale_s:
                    return Claim("busy", row["id"])
                row["claimed_at"] = self.clock
                row["attempts"] += 1
                return Claim("takeover", row["id"])
            recent = [
                r
                for r in self.rows.values()
                if r["user_id"] == user_id
                and r["status"] in ("sending", "sent")
                and self.clock - r["claimed_at"] < 86400
            ]
            if len(recent) >= daily_limit:
                return Claim("limit", None)
            if row is None:
                row = {"id": next(self._ids), "user_id": user_id, "attempts": 0, "draft_id": draft_id}
                self.rows[(slot, key)] = row
            row.update(
                status="sending",
                claimed_at=self.clock,
                attempts=row["attempts"] + 1,
                error_type=None,
                recipients=recipients,
                size=size,
                submission_id=None,
            )
            return Claim("new", row["id"])

    async def retire(self, user_id: int, slot: str, key: str | None, draft_id: str) -> bool:
        if key is None:
            return True
        async with self._lock:
            row = self.rows.get((slot, key))
            if row is None:
                row = {"id": next(self._ids), "user_id": user_id, "attempts": 0, "draft_id": draft_id}
                row["claimed_at"] = self.clock
                self.rows[(slot, key)] = row
            elif row["user_id"] != user_id or row["status"] in ("sending", "sent"):
                return False
            row["status"] = "retired"
            return True

    async def finish(self, claim_id: int, submission_id: str | None) -> None:
        self._by_id(claim_id).update(status="sent", submission_id=submission_id)

    async def fail(self, claim_id: int, error_type: str) -> None:
        self._by_id(claim_id).update(status="failed", error_type=error_type)

    async def confirm(self, slot: str, key: str | None) -> None:
        row = self.rows.get((slot, key))
        if row is not None and row["status"] == "sending":
            row["status"] = "sent"
