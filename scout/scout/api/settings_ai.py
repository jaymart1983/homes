"""Settings > AI cost: the caps of the Scout AI features and their settings (work package CH-5).

PLAN.md section 8.1. The old shared chat is gone (AIR-PLAN S1). The AiR spend is at GET /api/air/spend.

- GET   /api/settings/ai   The caps, the spend of the billing cycle and the settings.
- PATCH /api/settings/ai   Change the settings. Admin only.

Settings (table ops.setting):
- ai.billing_cycle_day: day of the month (1 to 28) when the API credit of the Claude plan refreshes.
- ai.route_b_active: true while route B of the agents is active. The lower caps then apply.
- ai.purchased_credit_active: true while the Console organization holds purchased credit.
- agents.route_b_paused: true while route B of the agents must not run.

Rules:
- Each route needs a full session of a person. An agent session gets 403.
- Each change needs the role admin, the Origin header and the CSRF token.
- Purchased credit on also turns the route B pause on. Purchased credit off does not turn the pause off.
  The owner turns the pause off in a separate change. While purchased credit is on, this change gets 409.
- Each change writes one ops.audit_log row with no value (the table rule for ops.setting).
- The worker cannot write ops.setting. So the app writes the route B pause.
"""

from __future__ import annotations

import logging
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from scout.ai import budget
from scout.auth.deps import check_change, get_pools, require_admin, require_user
from scout.auth.sessions import SessionInfo

router = APIRouter(
    prefix="/api/settings/ai",
    tags=["settings-ai"],
    dependencies=[Depends(require_user), Depends(check_change)],
)

Admin = Annotated[SessionInfo, Depends(require_admin)]
User = Annotated[SessionInfo, Depends(require_user)]

log = logging.getLogger("scout.api.settings_ai")

ROUTE = "PATCH /api/settings/ai"
SETTING_PURCHASED = "ai.purchased_credit_active"
SETTING_ROUTE_B_PAUSED = "agents.route_b_paused"


class AiSettingsChange(BaseModel):
    """Body of a settings change. Each field is optional. An absent field does not change."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    billing_cycle_day: Annotated[StrictInt, Field(ge=1, le=28)] | None = None
    route_b_active: StrictBool | None = None
    purchased_credit_active: StrictBool | None = None
    route_b_paused: StrictBool | None = None


def _usd(value: Decimal) -> float:
    return float(value)


async def _flag(conn: AsyncConnection, key: str) -> bool:
    """Return a true or false setting. A missing value is False. A bad value is True (fail closed)."""
    cur = await conn.execute("SELECT value FROM ops.setting WHERE key = %s", (key,))
    row = await cur.fetchone()
    raw = row[0] if row else None
    if raw is not None and not isinstance(raw, bool):
        log.warning("The setting %s is not true or false. Scout uses the value true.", key)
    return raw is not None and raw is not False


async def purchased_credit_active(conn: AsyncConnection) -> bool:
    """Return True while the Console organization holds purchased credit (owner setting)."""
    return await _flag(conn, SETTING_PURCHASED)


async def route_b_paused(conn: AsyncConnection) -> bool:
    """Return True when route B of the agents must not run. Purchased credit always pauses route B."""
    return await _flag(conn, SETTING_ROUTE_B_PAUSED) or await purchased_credit_active(conn)


def _cap_entry(state: budget.CapState, mode: str) -> dict[str, Any]:
    percent = Decimal(100) if state.cap_usd <= 0 else state.spent_usd * 100 / state.cap_usd
    return {
        "group": state.group,
        "cap_usd": _usd(state.cap_usd),
        "spent_usd": _usd(state.spent_usd),
        "left_usd": _usd(state.left_usd),
        "percent": round(float(percent), 1),
        "state": mode,
    }


async def _status(conn: AsyncConnection, *, can_edit: bool, now: datetime | None = None) -> dict[str, Any]:
    caps: list[dict[str, Any]] = []
    for group in budget.CAPS:
        state = await budget.cap_state(conn, group, now)
        caps.append(_cap_entry(state, "normal" if state.allowed else "paused"))
    start, route_b = await budget.read_cycle(conn, now)
    return {
        "cycle": {
            "day": start.day,
            "start": start.isoformat(),
            "next_start": budget.next_cycle_start(start).isoformat(),
        },
        "route_b_active": route_b,
        "purchased_credit_active": await purchased_credit_active(conn),
        "route_b_paused": await route_b_paused(conn),
        "caps": caps,
        "can_edit": can_edit,
    }


async def _write(conn: AsyncConnection, key: str, value: Any, actor: str) -> bool:
    """Write one setting. Return True when the value changed. Write one audit row for a change."""
    cur = await conn.execute("SELECT value FROM ops.setting WHERE key = %s FOR UPDATE", (key,))
    row = await cur.fetchone()
    if row is not None and type(row[0]) is type(value) and row[0] == value:
        return False
    await conn.execute(
        """
        INSERT INTO ops.setting (key, value, updated_by) VALUES (%s, %s, %s)
        ON CONFLICT (key) DO UPDATE
           SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by, updated_at = now()
        """,
        (key, Jsonb(value), actor),
    )
    # The audit row of ops.setting holds no value (constraint audit_log_no_secret_value).
    await conn.execute(
        "INSERT INTO ops.audit_log (actor, channel, route, table_name, row_id, action, field)"
        " VALUES (%s, 'ui', %s, 'ops.setting', %s, %s, 'value')",
        (actor, ROUTE, key, "insert" if row is None else "update"),
    )
    return True


@router.get("")
async def get_ai_settings(request: Request, user: User) -> dict:
    """Return the caps, the spend of the cycle and the settings."""
    async with get_pools(request).app.connection() as conn:
        return await _status(conn, can_edit=user.role == "admin")


@router.patch("")
async def change_ai_settings(change: AiSettingsChange, request: Request, admin: Admin) -> dict:
    """Change the settings. Return the new status and the keys that changed."""
    actor = f"user:{admin.user_id}"
    changed: list[str] = []
    async with get_pools(request).app.connection() as conn:
        async with conn.transaction():
            purchased = change.purchased_credit_active
            if purchased is None:
                purchased = await purchased_credit_active(conn)
            if change.route_b_paused is False and purchased:
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    "Purchased credit is active. Route B stays paused. Turn purchased credit off first.",
                )
            writes: list[tuple[str, Any]] = []
            if change.billing_cycle_day is not None:
                writes.append((budget.SETTING_CYCLE_DAY, change.billing_cycle_day))
            if change.route_b_active is not None:
                writes.append((budget.SETTING_ROUTE_B, change.route_b_active))
            if change.purchased_credit_active is not None:
                writes.append((SETTING_PURCHASED, change.purchased_credit_active))
            if change.purchased_credit_active is True:
                # Purchased credit removes the hard stop of the credit. Route B must not use it.
                writes.append((SETTING_ROUTE_B_PAUSED, True))
            elif change.route_b_paused is not None:
                writes.append((SETTING_ROUTE_B_PAUSED, change.route_b_paused))
            for key, value in writes:
                if await _write(conn, key, value, actor):
                    changed.append(key)
        out = await _status(conn, can_edit=True)
    out["changed"] = changed
    return out
