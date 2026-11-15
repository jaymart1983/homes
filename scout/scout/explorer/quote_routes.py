"""Quote entry form of the explorer (work package PC-8, subsystem-property-context.md sections 6.4 and 6.5).

A person enters the result of a real insurance quote. The app stores only the result. It stores no personal
data of the couple. Each change is one change set (origin explorer) with an audit row, so Recent changes
can undo it. After each change the app calculates the calibration of each area again.

The routes use the role scout_app. Only this role can write ops.setting. No route sends a request.
Each change needs a full session, the app Origin and the CSRF token.
The admin and the member can both enter quotes.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field, model_validator

from scout.auth.deps import check_change, get_pools, require_user
from scout.auth.sessions import SessionInfo
from scout.core import changesets
from scout.records import calibrate
from scout.records import insurance as ins

router = APIRouter(
    prefix="/api/explorer/insurance-quotes",
    tags=["explorer"],
    dependencies=[Depends(require_user), Depends(check_change)],
)

log = logging.getLogger(__name__)

MAX_USD = 50_000_000
QuoteId = Annotated[int, Path(ge=1, le=2**62)]


class QuoteBody(BaseModel):
    """One quote. The fields are the columns of core.insurance_quote that a person sets."""

    listing_id: int = Field(ge=1, le=2**62)
    carrier: str = Field(min_length=1, max_length=120)
    quoted_on: date
    line: Literal["ho3", "flood", "earthquake"]
    dwelling_limit: int | None = Field(default=None, gt=0, le=MAX_USD)
    deductible: int | None = Field(default=None, ge=0, le=MAX_USD)
    liability_limit: int | None = Field(default=None, ge=0, le=MAX_USD)
    premium: Decimal = Field(gt=0, le=1_000_000, max_digits=10, decimal_places=2)
    note: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def _check(self) -> QuoteBody:
        self.carrier = self.carrier.strip()
        if not self.carrier:
            raise ValueError("The carrier name is empty.")
        if self.note is not None:
            self.note = self.note.strip() or None
        if self.line == "ho3" and self.dwelling_limit is None:
            raise ValueError("An HO-3 quote needs the dwelling limit that the agent used.")
        if self.quoted_on > date.today() + timedelta(days=1):
            raise ValueError("The quote date is in the future.")
        if self.quoted_on < date(2020, 1, 1):
            raise ValueError("The quote date is before 2020.")
        return self


def _state(snap: calibrate.Snapshot, stored: dict[str, Any] | None) -> dict[str, Any]:
    """Return the quotes and the calibration for the form."""
    quotes = []
    for q in snap.quotes:
        use = snap.uses.get(int(q["id"]))
        quotes.append(
            {
                **q,
                "county_fips": use.county_fips if use else None,
                "used": bool(use and use.reason is None),
                "skip_reason": use.reason if use else None,
                "ratio": float(round(use.ratio, 4)) if use and use.ratio is not None else None,
            }
        )
    current = calibrate.calibration_value(snap)
    return jsonable_encoder(
        {
            "quotes": quotes,
            "calibration": stored or current,
            "stale": calibrate.is_stale(stored, snap),
            "areas": [{"county_fips": f, "name": calibrate.AREA_NAMES[f]} for f in calibrate.AREAS],
            "min_quotes": calibrate.MIN_QUOTES,
        }
    )


async def _calculate(conn: psycopg.AsyncConnection, user_id: int) -> dict[str, Any]:
    """Calculate and store the calibration. Raise InsuranceModelError when the model is not valid."""
    snap = await calibrate.recalculate(conn, changesets.user_actor(user_id))
    stored = await calibrate.load_calibration(conn)
    return _state(snap, stored)


async def _recalculate(conn: psycopg.AsyncConnection, user_id: int) -> dict[str, Any]:
    try:
        return await _calculate(conn, user_id)
    except ins.InsuranceModelError as exc:
        # The change is stored. Only the calculation did not run. A second call of the route is safe.
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from None


@router.get("")
async def list_quotes(request: Request) -> dict:
    """Return each quote, the stored calibration of each area and the stale flag."""
    async with get_pools(request).app.connection() as conn:
        try:
            snap = await calibrate.snapshot(conn)
            stored = await calibrate.load_calibration(conn)
        except ins.InsuranceModelError as exc:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from None
        return _state(snap, stored)


@router.get("/listing/{listing_id}")
async def listing_label(request: Request, listing_id: QuoteId) -> dict:
    """Return the address of one listing, so the person can check the listing id before the save."""
    async with get_pools(request).app.connection() as conn:
        cur = await conn.execute(
            "SELECT id, address_line, city, state FROM core.listing WHERE id = %s", (listing_id,)
        )
        row = await cur.fetchone()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The listing does not exist.")
    return {"id": row[0], "address_line": row[1], "city": row[2], "state": row[3]}


@router.post("", status_code=status.HTTP_201_CREATED)
async def add_quote(
    body: QuoteBody, request: Request, session: Annotated[SessionInfo, Depends(require_user)]
) -> dict:
    """Store one quote as one change set. Then calculate the calibration again.

    When the calculation fails, the route returns 201 with the field calibration_error and no state.
    The quote is stored, so the page must close the form. A second save would store the quote again.
    """
    async with get_pools(request).app.connection() as conn:
        if not await calibrate.listing_exists(conn, body.listing_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "The listing does not exist.")
        values = body.model_dump(mode="json", exclude_none=True)
        try:
            made = await calibrate.add_quote(conn, values, session.user_id)
        except calibrate.DuplicateQuote as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
        except psycopg.errors.IntegrityError as exc:
            name = getattr(exc.diag, "constraint_name", None)
            detail = f" Rule: {name}." if name else ""
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, "The value breaks a rule of the table." + detail
            ) from None
        await conn.commit()
        try:
            return {**made, **await _calculate(conn, session.user_id)}
        except ins.InsuranceModelError as exc:
            log.warning("Quote %s is stored, but the calibration did not run: %s", made["id"], exc)
            return {**made, "calibration_error": str(exc)}


async def _set_hidden(request: Request, quote_id: int, user_id: int, hide: bool) -> dict:
    async with get_pools(request).app.connection() as conn:
        try:
            done = await calibrate.set_quote_hidden(conn, quote_id, user_id, hide)
        except changesets.RowNotFound:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "The quote does not exist.") from None
        except calibrate.DuplicateQuote as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
        await conn.commit()
        return {**done, **await _recalculate(conn, user_id)}


@router.post("/recalculate")
async def recalculate(request: Request, session: Annotated[SessionInfo, Depends(require_user)]) -> dict:
    """Calculate the calibration of each area again from the stored quotes."""
    async with get_pools(request).app.connection() as conn:
        return await _recalculate(conn, session.user_id)


@router.post("/{quote_id}/hide")
async def hide_quote(
    request: Request, quote_id: QuoteId, session: Annotated[SessionInfo, Depends(require_user)]
) -> dict:
    """Hide one quote. The calibration ignores a hidden quote."""
    return await _set_hidden(request, quote_id, session.user_id, True)


@router.post("/{quote_id}/unhide")
async def unhide_quote(
    request: Request, quote_id: QuoteId, session: Annotated[SessionInfo, Depends(require_user)]
) -> dict:
    """Show a hidden quote again."""
    return await _set_hidden(request, quote_id, session.user_id, False)
