"""Mortgage profile and listing payment estimates (owner, 2026-11-18).

Routes (each needs a full session of an admin or a member. A PUT also needs the CSRF token and the origin):
- GET /api/mortgage/profile                the household profile, the offers, the DTI and the market rate.
- PUT /api/mortgage/profile                body {profile, offers}. Stores both and the derived terms.
- GET /api/mortgage/listings/{id}          the payment estimate of a listing with the household defaults.
  Query (temporary, never stored): down_pct, down_payment, rate_pct, term_years.

Privacy: the app role reads the profile (scout_app only). The listing estimate adds the DTI ratios and the
cash check for the household. No AI tool calls these routes. The AI gets mortgage.ai_view() in the worker.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from pydantic import BaseModel, Field, model_validator

from scout.auth.deps import check_change, get_pools, require_user
from scout.auth.sessions import SessionInfo
from scout.core import mortgage as m
from scout.core import mortgage_rates as mr
from scout.core import mortgage_store as store

router = APIRouter(
    prefix="/api/mortgage", tags=["mortgage"], dependencies=[Depends(require_user), Depends(check_change)]
)
User = Annotated[SessionInfo, Depends(require_user)]
HOUSEHOLD_ROLES = frozenset({"admin", "member"})

Money = Annotated[float | None, Field(ge=0, le=100_000_000)]
Pct = Annotated[float | None, Field(ge=0, le=100)]
SmallPct = Annotated[float | None, Field(ge=0, le=5)]
Score = Annotated[int | None, Field(ge=300, le=850)]


class Profile(BaseModel):
    income_amount: Money = None
    income_period: Literal["monthly", "annual"] = "annual"
    borrower1_score: Score = None
    borrower2_score: Score = None
    monthly_debts: Money = None
    down_cash: Money = None
    down_pct: Pct = None
    closing_reserve: Money = None
    loan_type: Literal["conventional", "fha", "va"] = "conventional"
    jumbo_aware: bool = True
    term_years: Literal[15, 30] = 30
    points_max: Annotated[float, Field(ge=0, le=4)] = 0
    pmi_rate_pct: SmallPct = None
    tax_rate_slco_pct: SmallPct = None
    tax_rate_utah_pct: SmallPct = None
    tax_rate_other_pct: SmallPct = None
    insurance_annual: Annotated[float | None, Field(ge=0, le=1_000_000)] = None
    closing_cost_pct: Annotated[float, Field(ge=0, le=10)] = 3


class Offer(BaseModel):
    kind: Literal["fixed", "relative_buydown"] = "fixed"
    lender: Annotated[str, Field(min_length=1, max_length=80)]
    rate_pct: Annotated[float | None, Field(gt=0, lt=20)] = None
    #: Points below the market estimate in year 1, 2 and 3 of a relative buydown, for example [2, 1].
    steps: Annotated[list[Annotated[float, Field(ge=0, le=5)]], Field(max_length=3)] = []
    apr_pct: Annotated[float | None, Field(gt=0, lt=20)] = None
    points: Annotated[float, Field(ge=0, le=5)] = 0
    lender_credits: Annotated[float, Field(ge=0, le=10_000_000)] = 0
    lock_days: Annotated[int | None, Field(ge=0, le=365)] = None
    lock_expires: date | None = None
    fees: Annotated[float, Field(ge=0, le=10_000_000)] = 0
    notes: Annotated[str, Field(max_length=2000)] = ""

    @model_validator(mode="after")
    def _terms(self) -> Offer:
        if self.kind == "fixed" and self.rate_pct is None:
            raise ValueError("A fixed offer needs rate_pct.")
        if self.kind == "relative_buydown":
            if not m.steps_of(self.steps):
                raise ValueError("A temporary buydown needs steps above 0, for example [2, 1].")
            self.rate_pct = None
        else:
            self.steps = []
        return self


class ProfileBody(BaseModel):
    profile: Profile
    offers: Annotated[list[Offer], Field(max_length=store.MAX_OFFERS)] = []


def _household(user: SessionInfo) -> None:
    if user.role not in HOUSEHOLD_ROLES:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the household can use the mortgage profile.")


async def _profile_view(conn: Any) -> dict[str, Any]:
    profile = await store.load_profile(conn)
    offers = await store.load_offers(conn)
    terms = await store.load_terms(conn)
    rows = await store.load_rates(conn)
    p = profile or {}
    income = m.income_monthly(p.get("income_amount"), str(p.get("income_period") or "annual"))
    ltv = mr.terms_ltv(terms)
    rate_type = terms.get("loan_type") or "conventional"
    market = mr.pick_market(
        rows,
        rate_type=rate_type,
        term_years=int(terms.get("term_years") or 30),
        band=terms.get("fico_band"),
        ltv_pct=ltv,
        today=date.today(),
    )
    return {
        "profile": profile,
        "offers": offers,
        "income_monthly": round(income, 2) if income is not None else None,
        "ratios": m.dti(income, p.get("monthly_debts")),
        "market": market,
        "market_basis": {"loan_type": rate_type, "term_years": terms.get("term_years"), "ltv_pct": ltv},
        "label": m.LABEL,
    }


@router.get("/profile")
async def get_profile(request: Request, user: User) -> dict[str, Any]:
    _household(user)
    async with get_pools(request).app.connection() as conn:
        return await _profile_view(conn)


@router.put("/profile")
async def put_profile(body: ProfileBody, request: Request, user: User) -> dict[str, Any]:
    _household(user)
    async with get_pools(request).app.connection() as conn:
        await store.save_profile(
            conn,
            body.profile.model_dump(),
            [o.model_dump() for o in body.offers],
            f"user:{user.user_id}",
        )
        return await _profile_view(conn)


@router.get("/listings/{listing_id}")
async def get_listing_estimate(
    request: Request,
    user: User,
    listing_id: Annotated[int, Path(ge=1, le=2**62)],
    down_pct: Annotated[float | None, Query(ge=0, le=100)] = None,
    down_payment: Annotated[float | None, Query(ge=0, le=100_000_000)] = None,
    rate_pct: Annotated[float | None, Query(gt=0, lt=20)] = None,
    term_years: Annotated[Literal[15, 30] | None, Query()] = None,
) -> dict[str, Any]:
    _household(user)
    overrides = {
        k: v
        for k, v in (
            ("down_pct", down_pct),
            ("down_payment", down_payment),
            ("rate_pct", rate_pct),
            ("term_years", term_years),
        )
        if v is not None
    }
    async with get_pools(request).app.connection() as conn:
        try:
            est = await store.estimate_for_listing(conn, listing_id, overrides)
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
        if est is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "The listing does not exist.")
        profile = await store.load_profile(conn) or {}
        terms = await store.load_terms(conn)
    # The inputs of the web calculator (lib/mortgage/calc.ts) for the temporary tweaks on the page.
    est["basis"] = {
        "price": est["price"],
        "tax_annual": est["tax"]["annual"],
        "insurance_annual": est["insurance"]["annual"],
        "hoa_monthly": est["hoa"]["monthly"],
        "loan_type": est["loan_type"],
        "term_years": est["term_years"],
        "pmi_steps": m.pmi_steps(terms, est["loan_type"], est["term_years"]),
    }
    income = m.income_monthly(profile.get("income_amount"), str(profile.get("income_period") or "annual"))
    first = est["scenarios"][0]["monthly"]["total"] if est["scenarios"] else None
    est["ratios"] = m.dti(income, profile.get("monthly_debts"), first)
    available = None
    if profile.get("down_cash") is not None or profile.get("closing_reserve") is not None:
        available = float(profile.get("down_cash") or 0) + float(profile.get("closing_reserve") or 0)
    est["cash_available"] = available
    est["overrides"] = overrides
    return est
