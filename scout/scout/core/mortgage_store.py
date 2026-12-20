"""Database steps of the mortgage feature (owner, 2026-11-18). The math is in scout.core.mortgage.

Roles:
- The profile and the offers (core.mortgage_profile, core.mortgage_offer): scout_app only.
  load_profile(), load_offers() and save_profile() run in the app.
- The derived terms (core.mortgage_terms), the rate cache (core.mortgage_rate) and the incentives
  (core.listing_incentive): the app and the worker. estimate_for_listing() runs in both.
  In the worker it reads no private table. Its result goes to an AI tool only through mortgage.ai_view().
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from scout.core import mortgage as m
from scout.core import mortgage_quotes as mq
from scout.core import mortgage_rates as mr

PROFILE_FIELDS = (
    "income_amount",
    "income_period",
    "borrower1_score",
    "borrower2_score",
    "monthly_debts",
    "down_cash",
    "down_pct",
    "closing_reserve",
    "loan_type",
    "jumbo_aware",
    "term_years",
    "points_max",
    "pmi_rate_pct",
    "tax_rate_slco_pct",
    "tax_rate_utah_pct",
    "tax_rate_other_pct",
    "insurance_annual",
    "closing_cost_pct",
)
OFFER_FIELDS = (
    "lender",
    "rate_pct",
    "apr_pct",
    "points",
    "lender_credits",
    "lock_days",
    "lock_expires",
    "fees",
    "notes",
    "kind",
    "steps",
)
MAX_OFFERS = 10
INCENTIVE_KINDS = ("relative_buydown", "permanent_buydown", "seller_credit", "advertised_rate", "other")
#: Older names that the AI or a cloud task can still send.
INCENTIVE_ALIASES = {"temporary_buydown": "relative_buydown"}
INCENTIVE_SOURCES = ("description", "photo", "research")
CONFORMING_KEY = "mortgage.conforming_limit"
RATE_DAYS = 45


async def _rows(conn: AsyncConnection, sql: str, params: Any = ()) -> list[dict[str, Any]]:
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(sql, params)  # type: ignore[arg-type]
    return list(await cur.fetchall())


def _plain(value: Any) -> Any:
    """Return a JSON-friendly value: a Decimal gives a float, a date gives its ISO text."""
    if value is None or isinstance(value, bool | int | str | dict):
        return value
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    if isinstance(value, date):
        return value.isoformat()
    try:
        return float(value)
    except (TypeError, ValueError):
        return str(value)


# ---------------------------------------------------------------- profile (app only)


async def load_profile(conn: AsyncConnection, user_id: int | None = None) -> dict[str, Any] | None:
    # The column names are constants of this module. No value of a person goes into the SQL text.
    if user_id is not None:
        sql = f"SELECT {', '.join(PROFILE_FIELDS)}, updated_at FROM core.mortgage_profile WHERE user_id = %s"  # noqa: S608
        rows = await _rows(conn, sql, (user_id,))
    else:
        sql = f"SELECT {', '.join(PROFILE_FIELDS)}, updated_at FROM core.mortgage_profile ORDER BY id LIMIT 1"  # noqa: S608
        rows = await _rows(conn, sql)
    if not rows:
        return None
    return {k: _plain(v) for k, v in rows[0].items()}


async def load_offers(conn: AsyncConnection, user_id: int | None = None) -> list[dict[str, Any]]:
    if user_id is not None:
        sql = (
            f"SELECT id, {', '.join(OFFER_FIELDS)} FROM core.mortgage_offer"  # noqa: S608
            " WHERE user_id = %s ORDER BY sort, id"
        )
        rows = await _rows(conn, sql, (user_id,))
    else:
        sql = f"SELECT id, {', '.join(OFFER_FIELDS)} FROM core.mortgage_offer ORDER BY sort, id"  # noqa: S608
        rows = await _rows(conn, sql)
    return [{k: _plain(v) for k, v in r.items()} for r in rows]


async def save_profile(
    conn: AsyncConnection,
    profile: Mapping[str, Any],
    offers: Sequence[Mapping[str, Any]],
    actor: str,
    *,
    user_id: int | None = None,
) -> dict[str, Any]:
    """Store the profile, replace the offers and write the derived terms, in one transaction."""
    async with conn.transaction():
        values = [profile.get(f) for f in PROFILE_FIELDS]
        cols = ", ".join(PROFILE_FIELDS)
        marks = ", ".join(["%s"] * len(PROFILE_FIELDS))
        updates = ", ".join(f"{f} = EXCLUDED.{f}" for f in PROFILE_FIELDS)
        if user_id is not None:
            sql = (
                f"INSERT INTO core.mortgage_profile (user_id, {cols}, updated_by)"  # noqa: S608
                f" VALUES (%s, {marks}, %s)"
                f" ON CONFLICT (user_id) WHERE user_id IS NOT NULL DO UPDATE"
                f" SET {updates}, updated_by = EXCLUDED.updated_by, updated_at = now()"
            )
            await conn.execute(sql, (user_id, *values, actor))
            await conn.execute("DELETE FROM core.mortgage_offer WHERE user_id = %s", (user_id,))
            for n, offer in enumerate(offers[:MAX_OFFERS]):
                await conn.execute(
                    f"INSERT INTO core.mortgage_offer (user_id, {', '.join(OFFER_FIELDS)}, sort)"  # noqa: S608
                    f" VALUES (%s, {', '.join(['%s'] * len(OFFER_FIELDS))}, %s)",
                    (user_id, *[offer.get(f) for f in OFFER_FIELDS], n),
                )
        else:
            sql = (
                f"INSERT INTO core.mortgage_profile (id, {cols}, updated_by) VALUES (1, {marks}, %s)"  # noqa: S608
                f" ON CONFLICT (id) DO UPDATE SET {updates}, updated_by = EXCLUDED.updated_by,"
                " updated_at = now()"
            )
            await conn.execute(sql, (*values, actor))
            await conn.execute("DELETE FROM core.mortgage_offer WHERE user_id IS NULL")
            for n, offer in enumerate(offers[:MAX_OFFERS]):
                await conn.execute(
                    f"INSERT INTO core.mortgage_offer ({', '.join(OFFER_FIELDS)}, sort)"  # noqa: S608
                    f" VALUES ({', '.join(['%s'] * len(OFFER_FIELDS))}, %s)",
                    (*[offer.get(f) for f in OFFER_FIELDS], n),
                )
        stored_profile = await load_profile(conn, user_id=user_id)
        stored_offers = await load_offers(conn, user_id=user_id)
        terms = m.derive_terms(stored_profile, stored_offers)
        # The pinned market rate is a choice of the mortgage page. A profile save keeps it.
        pinned = (await load_terms(conn, user_id=user_id)).get("pinned")
        if pinned:
            terms["pinned"] = pinned
        if user_id is not None:
            await conn.execute("DELETE FROM core.mortgage_terms WHERE user_id IS NULL")
            await conn.execute(
                "INSERT INTO core.mortgage_terms (user_id, terms) VALUES (%s, %s)"
                " ON CONFLICT (user_id) WHERE user_id IS NOT NULL"
                " DO UPDATE SET terms = EXCLUDED.terms, updated_at = now()",
                (user_id, Jsonb(terms)),
            )
        else:
            await conn.execute(
                "INSERT INTO core.mortgage_terms (id, terms) VALUES (1, %s)"
                " ON CONFLICT (id) DO UPDATE SET terms = EXCLUDED.terms, updated_at = now()",
                (Jsonb(terms),),
            )
    return {"profile": stored_profile, "offers": stored_offers, "terms": terms}


# ---------------------------------------------------------------- shared reads (app and worker)


async def load_terms(conn: AsyncConnection, user_id: int | None = None) -> dict[str, Any]:
    """Return the derived terms for user_id, or the defaults when no profile is saved yet."""
    if user_id is not None:
        cur = await conn.execute("SELECT terms FROM core.mortgage_terms WHERE user_id = %s", (user_id,))
    else:
        cur = await conn.execute(
            "SELECT terms FROM core.mortgage_terms ORDER BY updated_at DESC, id DESC LIMIT 1"
        )
    row = await cur.fetchone()
    return dict(row[0]) if row and isinstance(row[0], dict) else m.default_terms()


async def conforming_limit(conn: AsyncConnection) -> int:
    cur = await conn.execute("SELECT value FROM ops.setting WHERE key = %s", (CONFORMING_KEY,))
    row = await cur.fetchone()
    value = row[0] if row else None
    if isinstance(value, int) and not isinstance(value, bool) and 300_000 <= value <= 3_000_000:
        return value
    return m.CONFORMING_LIMIT


async def load_rates(conn: AsyncConnection) -> list[dict[str, Any]]:
    return await _rows(
        conn,
        "SELECT source, query_key, as_of, loan_type, term_years, ltv_pct, query, median_rate"
        " FROM core.mortgage_rate WHERE as_of > current_date - %s ORDER BY as_of DESC, id DESC LIMIT 200",
        (RATE_DAYS,),
    )


async def listing_facts(conn: AsyncConnection, listing_id: int) -> dict[str, Any] | None:
    rows = await _rows(
        conn,
        """
        SELECT l.id, l.list_price, l.county, l.state, l.hoa_fee_monthly,
               d.insurance_estimate AS redfin_insurance, d.property_tax_rate, d.tax_history,
               (SELECT e.ho3_mid FROM core.insurance_estimate e WHERE e.listing_id = l.id
                 ORDER BY e.computed_at DESC LIMIT 1) AS insurance_estimate
          FROM core.listing l LEFT JOIN core.listing_detail d ON d.listing_id = l.id
         WHERE l.id = %s AND l.hidden_at IS NULL
        """,
        (listing_id,),
    )
    if not rows:
        return None
    facts = {k: _plain(v) for k, v in rows[0].items()}
    facts.update(await _tax_amounts(conn, listing_id))
    return facts


async def _tax_amounts(conn: AsyncConnection, listing_id: int) -> dict[str, Any]:
    """Return tax_paid (the newest bill of core.tax_history) and tax_parcel (the parcel estimate for a new
    owner) of scout.records.tax_estimate. A failure gives no value. The caller then uses a rate.
    """
    from scout.records import tax_estimate

    try:
        async with conn.transaction():
            raw = await tax_estimate.estimate_for_listing(conn, listing_id)
    except Exception:  # noqa: BLE001 - the payment works with a rate.
        return {}
    out: dict[str, Any] = {}
    paid = raw.get("current_owner")
    if isinstance(paid, Mapping) and paid.get("amount") is not None:
        out["tax_paid"] = {"amount": float(paid["amount"]), "year": paid.get("year")}
    new = raw.get("new_owner") or {}
    if new.get("status") == "ok" and new.get("amount_usd"):
        out["tax_parcel"] = float(new["amount_usd"])
    return out


async def listing_incentives(
    conn: AsyncConnection, listing_ids: Sequence[int]
) -> dict[int, list[dict[str, Any]]]:
    rows = await _rows(
        conn,
        "SELECT id, listing_id, kind, schedule, rate_pct, credit_usd, points, fees_usd, conditions, lender,"
        " expires_on, source,"
        " source_ref, quote, found_by, found_at FROM core.listing_incentive"
        " WHERE listing_id = ANY(%s) AND hidden_at IS NULL ORDER BY found_at DESC, id DESC",
        (list(listing_ids),),
    )
    out: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        out.setdefault(int(r["listing_id"]), []).append({k: _plain(v) for k, v in r.items()})
    return out


def market_for(
    terms: Mapping[str, Any],
    b: m.Basis,
    rows: Sequence[Mapping[str, Any]],
    today: date,
    quotes: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any] | None:
    """Return the market rate of a listing. Order (owner, 2026-11-18): the rate that the household pinned on
    the mortgage page, then the median of the matched public sources ("Get rates"), then the rate cache
    (CFPB, else PMMS adjusted for our profile).
    """
    pinned = terms.get("pinned")
    if (
        isinstance(pinned, Mapping)
        and pinned.get("term_years") == b.term_years
        and pinned.get("loan_type") == b.rate_type
        and pinned.get("rate_pct")
    ):
        return {
            "rate_pct": float(pinned["rate_pct"]),
            "source": "pinned",
            "label": f"Pinned: {pinned.get('label') or pinned.get('source')}",
            "as_of": pinned.get("as_of"),
            "stale": False,
            "estimate": True,
        }
    median, picked = mq.matched_median(quotes, b.rate_type, b.term_years)
    if median is not None:
        dates = [d for d in (mq.parse_date(q.get("as_of")) for q in picked) if d is not None]
        names = ", ".join(sorted({mq.BY_KEY[str(q["source"])].label.split(" (")[0] for q in picked}))
        return {
            "rate_pct": median,
            "source": "quotes",
            "label": f"Median of {len(picked)} public sources ({names})",
            "as_of": max(dates).isoformat() if dates else None,
            "stale": bool(dates and (today - max(dates)).days > mr.STALE_DAYS),
            "estimate": True,
        }
    return mr.pick_market(
        rows,
        rate_type=b.rate_type,
        term_years=b.term_years,
        band=terms.get("fico_band"),
        ltv_pct=b.ltv_pct,
        today=today,
    )


QUOTE_DAYS = 7


async def load_quotes(conn: AsyncConnection) -> list[dict[str, Any]]:
    """Return the public rate rows of the last 7 days ("Get rates")."""
    rows = await _rows(
        conn,
        "SELECT id, source, product, loan_type, term_years, rate_pct, apr_pct, points, as_of, url,"
        " assumptions,"
        " fetched_at FROM core.mortgage_quote WHERE fetched_at > now() - make_interval(days => %s)"
        " ORDER BY source, term_years DESC NULLS LAST, rate_pct",
        (QUOTE_DAYS,),
    )
    return [{k: _plain(v) for k, v in r.items()} for r in rows]


async def estimate_for_listing(
    conn: AsyncConnection,
    listing_id: int,
    overrides: Mapping[str, Any] | None = None,
    *,
    today: date | None = None,
    user_id: int | None = None,
) -> dict[str, Any] | None:
    """Return the full estimate of a listing with the user's mortgage defaults. None: no visible listing.

    Raise ValueError when the listing has no price.
    """
    facts = await listing_facts(conn, listing_id)
    if facts is None:
        return None
    terms = await load_terms(conn, user_id=user_id)
    limit = await conforming_limit(conn)
    day = today or date.today()
    b = m.basis(terms, facts, overrides, conforming_limit=limit)
    rates, quotes = await load_rates(conn), await load_quotes(conn)
    market = market_for(terms, b, rates, day, quotes)
    # The rate of the other rate type gives the jumbo spread and the conforming rate of the jumbo compare.
    other: dict[str, Any] | None = None
    if b.loan_type == "conventional" and terms.get("jumbo_aware", True):
        if b.rate_type == "jumbo":
            alt = m.conforming_basis(terms, facts, b, overrides, conforming_limit=limit)
            other = market_for(terms, alt, rates, day, quotes)
        else:
            other = market_for(terms, dataclasses.replace(b, rate_type="jumbo"), rates, day, quotes)
    incentives = (await listing_incentives(conn, [listing_id])).get(listing_id, [])
    return m.estimate(terms, facts, market, incentives, overrides, conforming_limit=limit, other_market=other)


# ---------------------------------------------------------------- incentives


_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _text(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def _small(value: Any, name: str, high: float) -> float | None:
    if not isinstance(value, int | float) or isinstance(value, bool) or not value:
        return None
    if not 0 < value <= high:
        raise ValueError(f"{name} must be more than 0 and {high:g} or less.")
    return float(value)


def clean_incentive(a: Mapping[str, Any]) -> dict[str, Any]:
    """Return a checked incentive row. Raise ValueError with a short reason."""
    kind = INCENTIVE_ALIASES.get(str(a.get("kind")), a.get("kind"))
    if kind not in INCENTIVE_KINDS:
        raise ValueError(f"kind must be one of: {', '.join(INCENTIVE_KINDS)}.")
    source = a.get("source")
    if source not in INCENTIVE_SOURCES:
        raise ValueError("source must be description, photo or research.")
    schedule = _text(a.get("schedule"), 20) or None
    if schedule is not None:
        m.parse_schedule(schedule)
    rate = a.get("rate_pct")
    rate = float(rate) if isinstance(rate, int | float) and not isinstance(rate, bool) and rate else None
    if rate is not None and not 0 < rate < 20:
        raise ValueError("rate_pct must be more than 0 and less than 20.")
    credit = a.get("credit_usd")
    credit = (
        float(credit) if isinstance(credit, int | float) and not isinstance(credit, bool) and credit else None
    )
    if credit is not None and not 0 < credit <= 1_000_000:
        raise ValueError("credit_usd must be more than 0 and 1,000,000 or less.")
    if kind == "relative_buydown" and schedule is None:
        raise ValueError("A relative buydown needs a schedule, for example 2-1 (points below the base rate).")
    if schedule is not None and not m.steps_of(schedule):
        raise ValueError("The schedule must have a step above 0, for example 2-1 or 1-0.")
    points = _small(a.get("points"), "points", 5)
    fees = _small(a.get("fees_usd"), "fees_usd", 100_000)
    if kind in ("permanent_buydown", "advertised_rate") and rate is None:
        raise ValueError("This kind needs rate_pct.")
    if kind == "seller_credit" and credit is None:
        raise ValueError("A seller credit needs credit_usd.")
    expires = _text(a.get("expires_on"), 10) or None
    if expires is not None:
        if not _DATE.match(expires):
            raise ValueError("expires_on must be a date like 2026-12-31.")
        date.fromisoformat(expires)
    return {
        "kind": kind,
        "schedule": schedule,
        "rate_pct": rate,
        "credit_usd": credit,
        "points": points,
        "fees_usd": fees,
        "conditions": _text(a.get("conditions"), 500),
        "lender": _text(a.get("lender"), 120),
        "expires_on": expires,
        "source": source,
        "source_ref": _text(a.get("source_ref"), 500),
        "quote": _text(a.get("quote"), 300),
    }


async def record_incentive(
    conn: AsyncConnection, listing_id: int, data: Mapping[str, Any], found_by: str
) -> tuple[int, bool]:
    """Store one incentive. The same kind and terms again update the row. Return (id, created).

    Raise ValueError for bad data or LookupError for an unknown listing.
    """
    row = clean_incentive(data)
    cur = await conn.execute("SELECT 1 FROM core.listing WHERE id = %s AND hidden_at IS NULL", (listing_id,))
    if await cur.fetchone() is None:
        raise LookupError(f"Scout has no visible listing {listing_id}.")
    who = _text(found_by, 80) or "air"
    cur = await conn.execute(
        """
        UPDATE core.listing_incentive
           SET found_at = now(), found_by = %(by)s,
               conditions = coalesce(nullif(%(conditions)s, ''), conditions),
               lender = coalesce(nullif(%(lender)s, ''), lender),
               expires_on = coalesce(%(expires_on)s, expires_on),
               source = %(source)s, source_ref = coalesce(nullif(%(source_ref)s, ''), source_ref),
               quote = coalesce(nullif(%(quote)s, ''), quote),
               points = coalesce(%(points)s, points), fees_usd = coalesce(%(fees_usd)s, fees_usd)
         WHERE id = (SELECT id FROM core.listing_incentive
                      WHERE listing_id = %(listing)s AND kind = %(kind)s AND hidden_at IS NULL
                        AND schedule IS NOT DISTINCT FROM %(schedule)s
                        AND rate_pct IS NOT DISTINCT FROM %(rate_pct)s::numeric
                        AND credit_usd IS NOT DISTINCT FROM %(credit_usd)s::numeric
                      ORDER BY id LIMIT 1)
        RETURNING id
        """,
        {**row, "listing": listing_id, "by": who},
    )
    found = await cur.fetchone()
    if found is not None:
        return int(found[0]), False
    cur = await conn.execute(
        """
        INSERT INTO core.listing_incentive (listing_id, kind, schedule, rate_pct, credit_usd, points,
                                            fees_usd, conditions, lender, expires_on, source, source_ref,
                                            quote, found_by)
        VALUES (%(listing)s, %(kind)s, %(schedule)s, %(rate_pct)s, %(credit_usd)s, %(points)s,
                %(fees_usd)s,
                %(conditions)s, %(lender)s, %(expires_on)s, %(source)s, %(source_ref)s, %(quote)s, %(by)s)
        RETURNING id
        """,
        {**row, "listing": listing_id, "by": who},
    )
    created = await cur.fetchone()
    assert created is not None
    return int(created[0]), True


def _usd(value: float) -> str:
    return f"${value:,.0f}"


def financing_line(est: Mapping[str, Any], inc: Mapping[str, Any]) -> str:
    """Return one short line of a File summary: the incentive and its second payment.

    A temporary rate goes out as its rich-text token [[temp:...|...]]. The web shows it with a marker and the
    explanation on hover, focus or tap. The real cost of a relative buydown is the payment from year 3 on.
    """
    base = next((s for s in est.get("scenarios") or [] if s["key"] == "market"), None)
    head = f"[[listing:{est['listing_id']}]] {inc['label']} ({inc.get('source')})"
    if inc.get("years"):
        years = inc["years"]
        early = ", ".join(f"year {y['year']} {_usd(y['monthly']['total'])}" for y in years[:-1])
        last = years[-1]
        return (
            f"{head}: {inc['token']}: {early}, then {_usd(last['monthly']['total'])} a month from year "
            f"{last['year'].rstrip('+')} at {last['rate']:g}%. "
            f"The real cost is the year {last['year']} payment "
            "(estimate)."
        )
    if inc.get("kind") == "advertised_rate" and inc.get("teaser_monthly"):
        real = (
            f" The real cost at the market rate is {_usd(inc['monthly']['total'])} a month."
            if inc.get("monthly")
            else ""
        )
        return (
            f"{head}: {inc['token']} gives {_usd(inc['teaser_monthly']['total'])} a month.{real} (estimate)"
        )
    if inc.get("monthly"):
        tail = f" vs {_usd(base['monthly']['total'])} at the market rate" if base else ""
        rate = inc.get("effective_rate_pct")
        at = f" at {rate:g}%" if rate is not None else ""
        return f"{head}: {_usd(inc['monthly']['total'])} a month{at}{tail} (estimate)."
    return f"{head}: no payment estimate."


async def financing_lines(conn: AsyncConnection, listing_ids: Sequence[int], *, limit: int = 12) -> list[str]:
    """Return the financing incentive lines of the listings of a File (for the executive summary)."""
    found = await listing_incentives(conn, listing_ids)
    lines: list[str] = []
    for lid in listing_ids:
        if lid not in found:
            continue
        try:
            est = await estimate_for_listing(conn, lid)
        except ValueError:
            continue
        if est is None:
            continue
        for inc in est["incentives"]:
            lines.append(financing_line(est, inc))
            if len(lines) >= limit:
                return lines
    return lines


async def set_pinned(
    conn: AsyncConnection, quote_id: int | None, *, user_id: int | None = None
) -> dict[str, Any] | None:
    """Pin one public rate row as our market rate, or clear the pin. Return the pin. Raise LookupError."""
    pinned: dict[str, Any] | None = None
    if quote_id is not None:
        rows = await _rows(
            conn,
            "SELECT id, source, product, loan_type, term_years, rate_pct, as_of FROM core.mortgage_quote"
            " WHERE id = %s",
            (quote_id,),
        )
        if not rows:
            raise LookupError("The rate row does not exist. Get the rates again.")
        q = {k: _plain(v) for k, v in rows[0].items()}
        pinned = {
            "quote_id": q["id"],
            "source": q["source"],
            "label": f"{mq.BY_KEY[q['source']].label.split(' (')[0]} {q['product']}",
            "loan_type": q["loan_type"],
            "term_years": q["term_years"],
            "rate_pct": q["rate_pct"],
            "as_of": q["as_of"],
        }
    async with conn.transaction():
        terms = await load_terms(conn, user_id=user_id)
        terms["pinned"] = pinned
        if user_id is not None:
            await conn.execute(
                "INSERT INTO core.mortgage_terms (user_id, terms) VALUES (%s, %s)"
                " ON CONFLICT (user_id) WHERE user_id IS NOT NULL"
                " DO UPDATE SET terms = EXCLUDED.terms, updated_at = now()",
                (user_id, Jsonb(terms)),
            )
        else:
            await conn.execute(
                "INSERT INTO core.mortgage_terms (id, terms) VALUES (1, %s)"
                " ON CONFLICT (id) DO UPDATE SET terms = EXCLUDED.terms, updated_at = now()",
                (Jsonb(terms),),
            )
    return pinned
