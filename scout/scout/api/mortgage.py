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
from types import SimpleNamespace
from typing import Annotated, Any, Literal, cast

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
    # The same order as a listing: the pinned rate, the median of the public sources, then the rate cache.
    loan = SimpleNamespace(rate_type=rate_type, term_years=int(terms.get("term_years") or 30), ltv_pct=ltv)
    market = store.market_for(terms, cast(m.Basis, loan), rows, date.today(), await store.load_quotes(conn))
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
        # The cash to close (all in) and the down cap of the profile, for the cash tweak of the web.
        "cash": terms.get("down_cash"),
        "down_pct_cap": terms.get("down_pct") if terms.get("down_cash") is not None else None,
        "closing_cost_pct": float(terms.get("closing_cost_pct") or m.DEFAULT_CLOSING_PCT),
        "least_down_pct": m.MIN_DOWN_PCT.get(est["loan_type"], 3.0),
        # The conforming limit of the jumbo compare. None: not a conventional loan.
        "conforming_limit": (est.get("conforming") or {}).get("limit"),
    }
    income = m.income_monthly(profile.get("income_amount"), str(profile.get("income_period") or "annual"))
    first = est["scenarios"][0]["monthly"]["total"] if est["scenarios"] else None
    est["ratios"] = m.dti(income, profile.get("monthly_debts"), first)
    # The cash to close of the profile is all in (owner, 2026-11-18). The reserve stays in the bank.
    available = float(profile["down_cash"]) if profile.get("down_cash") is not None else None
    est["cash_available"] = available
    est["overrides"] = overrides
    return est


# ---------------------------------------------------------------- "Get rates"


class PinBody(BaseModel):
    quote_id: Annotated[int | None, Field(ge=1, le=2**62)] = None


async def _quotes_view(conn: Any) -> dict[str, Any]:
    from scout.core import mortgage_quotes as mq
    from scout.jobs import mortgage_rates as job

    terms = await store.load_terms(conn)
    quotes = await store.load_quotes(conn)
    cur = await conn.execute("SELECT source, outcome, note, fetched_at FROM core.mortgage_quote_source")
    status = {
        str(r[0]): {"outcome": r[1], "note": r[2], "fetched_at": r[3].isoformat()}
        for r in await cur.fetchall()
    }
    cur = await conn.execute(
        "SELECT 1 FROM jobs.procrastinate_jobs WHERE task_name = %s AND status IN ('todo', 'doing')",
        (job.QUOTES_TASK,),
    )
    fetching = await cur.fetchone() is not None
    loan_type = str(terms.get("loan_type") or "conventional")
    term = int(terms.get("term_years") or 30)
    median, picked = mq.matched_median(quotes, loan_type, term)
    picked_ids = {q["id"] for q in picked}
    sources = []
    for src in mq.SOURCES:
        rows = [{**q, "matched": q["id"] in picked_ids} for q in quotes if q["source"] == src.key]
        sources.append(
            {
                "key": src.key,
                "label": src.label,
                "kind": src.kind,
                "note": src.note,
                "url": src.url,
                "status": status.get(src.key),
                "rows": rows,
            }
        )
    return {
        "query": {
            "loan_type": loan_type,
            "term_years": term,
            "ltv_pct": mr.terms_ltv(terms),
            "credit_band": terms.get("fico_band"),
        },
        "sources": sources,
        "median_pct": median,
        "matched": len(picked),
        "pinned": terms.get("pinned"),
        "fetching": fetching,
        "label": m.LABEL,
    }


@router.get("/rates")
async def get_rates(request: Request, user: User) -> dict[str, Any]:
    _household(user)
    async with get_pools(request).app.connection() as conn:
        return await _quotes_view(conn)


@router.post("/rates/fetch")
async def fetch_rates(request: Request, user: User) -> dict[str, Any]:
    """Queue one fetch of the public rate sources. A fetch of the last 6 hours (setting) is reused."""
    from psycopg.types.json import Jsonb

    from scout.jobs import mortgage_rates as job

    _household(user)
    async with get_pools(request).app.connection() as conn:
        cur = await conn.execute("SELECT value FROM ops.setting WHERE key = %s", (job.SETTING_CACHE,))
        row = await cur.fetchone()
        hours = row[0] if row and isinstance(row[0], int) and 1 <= row[0] <= 48 else 6
        cur = await conn.execute(
            "SELECT count(*) FILTER (WHERE fetched_at > now() - make_interval(hours => %s)), count(*)"
            " FROM core.mortgage_quote_source",
            (hours,),
        )
        fresh, total = await cur.fetchone() or (0, 0)
        queued = False
        if not (total and fresh == total):
            cur = await conn.execute(
                "INSERT INTO jobs.procrastinate_jobs (queue_name, task_name, lock, queueing_lock, args)"
                " VALUES (%s, %s, %s, %s, %s)"
                " ON CONFLICT (queueing_lock) WHERE status = 'todo' DO NOTHING RETURNING id",
                (job.QUOTES_QUEUE, job.QUOTES_TASK, job.QUOTES_LOCK, job.QUOTES_LOCK, Jsonb({})),
            )
            queued = await cur.fetchone() is not None
        view = await _quotes_view(conn)
    return {**view, "queued": queued, "cached": not queued and bool(total and fresh == total)}


@router.put("/rates/pin")
async def pin_rate(body: PinBody, request: Request, user: User) -> dict[str, Any]:
    _household(user)
    async with get_pools(request).app.connection() as conn:
        try:
            await store.set_pinned(conn, body.quote_id)
        except LookupError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        return await _quotes_view(conn)
