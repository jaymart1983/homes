"""Property context view of one listing (work package PC-9).

Source: subsystem-property-context.md sections 4.3, 5.4, 6.5 and 6.6.

The listing panel (GET /api/listings/{id}/property-context) and the MCP read tool get_property_context
show the same view. Both call load(). Thus the two outputs have the same values, except the quotes.

The view has these parts:
- insurance: the title "Insurance estimate (not a quote)", the range text, the middle value, the status,
  the Redfin value, separate flood and earthquake lines, the real quotes and the detail data.
  The MCP tool gets the number of quotes only (load with include_quotes=False). The migration of PC-1
  keeps core.insurance_quote away from the AI, and no owner decision permits the quotes on /mcp.
- tax: the tax that the current owner paid and the estimated tax of a new owner (PC-11).
- hazards and transit: the stored values of core.listing_context (PC-5).
- parcel: the matched parcel and the parcel number.
- permit_links: the permit portal of the city. The server never opens a portal.

Rules:
- load() reads stored rows only. It sends no request, writes no row and queues no job.
- Each text is plain text. Each amount is whole USD.
- The rules of section 6.5 select the primary value. scout.records.calibrate stores the rule of each area.
- The rule and the status come from the setting insurance.calibration. The values come from the stored
  estimate row. When the row does not agree with the calibration of the area, no rule applies and the
  status has the text "Recalculation pending".

The functions of the first part are pure.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

from psycopg.rows import dict_row

from scout.records import calibrate as cal
from scout.records import insurance as ins
from scout.records import tax_estimate as tax

if TYPE_CHECKING:
    from psycopg import AsyncConnection

TITLE = "Insurance estimate (not a quote)"
NO_ESTIMATE = "Insurance: no estimate available"
MODEL_NOT_USED = "Model not used (low confidence)"
REDFIN_NOT_AVAILABLE = "Redfin estimate: not available"
FLOOD_NOT_INCLUDED = "Flood: not included in home insurance"
FLOOD_POLICY_NOTE = (
    "These are costs of existing flood policies. They are not a price for a new buyer. "
    "The X, B and C values are the cost for owners who chose flood insurance."
)
FLOOD_INFO_NOTE = "The values come from First Street through Redfin. The unit is probably USD each year."
TAX_HISTORY_NOT_AVAILABLE = "Tax history: not available"
NOT_CALIBRATED_NOTE = "Accuracy for this house is not known until calibration."
UTAH_RANGE_NOTE = "Half of the carriers in a 2025 Utah state sample priced a similar house in this range."
IDAHO_RANGE_NOTE = (
    "The low value is 0.80 times the middle value. The high value is 1.35 times the middle value. "
    "These factors have no data."
)
REFERENCE_SCENARIO = (
    "Taylorsville 84123, Utah 2025 carrier table: HO-3, dwelling 450,000 USD, house 10 years old, "
    "fire protection class 1 to 6, liability 300,000 USD, deductible 1,000 USD, no discounts. 15 carriers."
)
#: The assumption list of design section 6.2. Each one is an unsourced estimate.
ASSUMPTIONS: tuple[str, ...] = (
    "The premium changes with the dwelling coverage in the same shape as the NAIC 2023 band averages "
    "of the state.",
    "The Taylorsville spread (25th and 75th percentile relative to the median) is valid for all ZIP codes "
    "in Salt Lake County.",
    "The same spread is valid for Lehi in Utah County.",
    "The age factors are relative to the 10-year-old reference house.",
    "Idaho: T = 1.15 is an unsourced estimate. The Idaho low and high factors 0.80 and 1.35 have no data.",
)
#: Sources of the model (design section 6.6). The URL of each one comes from the ref tables.
SOURCES: tuple[tuple[str, str], ...] = (
    ("naic", "NAIC 2023 homeowners report, HO-3 band table"),
    ("utah_table", "Utah 2025 carrier price table (Taylorsville sample)"),
    ("icc", "ICC 2026 Building Valuation Data"),
    ("openfema", "OpenFEMA NFIP policies"),
    ("hazards", "Hazard layers (FEMA NFHL, UGS, SGID, FFSL, Ada County, Boise, FEMA National Risk Index)"),
)
FACTOR_LABELS: Mapping[str, str] = {
    "built_before_1960": "Built before 1960",
    "built_after_2015": "Built after 2015",
    "private_pool": "Private pool",
    "ut_wildfire": "Utah high-risk wildfire boundary",
    "id_wildfire": "Idaho wildfire area",
    "roof_unknown": "Roof age unknown",
}
#: County Treasurer page for the real tax bill (design section 5.4). A link for a person only.
#: Each page gave HTTP 200 on 2026-11-15. The server never opens a link.
TREASURER_LINKS: Mapping[str, tuple[str, str]] = {
    "49035": ("Salt Lake County Treasurer", "https://www.saltlakecounty.gov/treasurer/"),
    "49049": ("Utah County Treasurer", "https://treasurer.utahcounty.gov/"),
    "16001": ("Ada County Treasurer", "https://adacounty.id.gov/treasurer/"),
}
PERMIT_LINK_KINDS: tuple[str, ...] = ("permit_portal", "permit_report")
MAX_QUOTES = 20
RECALCULATION_PENDING = "Recalculation pending"
#: Two calibration factors are equal when they differ by less than this value. k_area has 4 decimal places.
_K_TOLERANCE = 0.00005
_TEN = Decimal(10)


# ------------------------------------------------------------------------------------------ pure part


def money(value: int) -> str:
    """Return whole USD with a comma for each 1,000."""
    return f"{int(value):,}"


def about(value: int) -> int:
    """Round half up to 10 USD, for the "About" text of design section 6.6."""
    return int((Decimal(int(value)) / _TEN).quantize(Decimal(1), rounding=ROUND_HALF_UP) * _TEN)


def _float(value: Any) -> float | None:
    """Return a JSON number, or None for a value that is not a finite number."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return float(number) if number.is_finite() else None


def _iso(value: Any) -> str | None:
    if isinstance(value, datetime | date):
        return value.isoformat()
    return value if isinstance(value, str) else None


def redfin_text(amount: int | None) -> str:
    if amount is None:
        return REDFIN_NOT_AVAILABLE
    return f"Redfin estimate: {money(amount)} USD (method not published)"


def _range_note(state: str, k_area: float | None) -> str:
    first = UTAH_RANGE_NOTE if state == "UT" else IDAHO_RANGE_NOTE
    if k_area is None:
        return f"{first} {NOT_CALIBRATED_NOTE}"
    return f"{first} The values include the calibration factor {k_area:g} of the area."


def _recalculation_pending(estimate: Mapping[str, Any], area: Mapping[str, Any] | None) -> bool:
    """Return True when the stored estimate row does not agree with the stored calibration of its area.

    This occurs between a change of the calibration and the next run of the job insurance.estimate.
    """
    area_k = _float(area.get("k_area")) if area and area.get("state") == "calibrated" else None
    row_k = _float(estimate.get("k_area")) if estimate.get("calibrated") else None
    if area and area.get("state") == "calibrated":
        # A calibrated area with no stored factor cannot agree with a row.
        return row_k is None or area_k is None or abs(row_k - area_k) >= _K_TOLERANCE
    return row_k is not None


def _model_view(
    estimate: Mapping[str, Any], state: str, view: cal.ListingView, k_area: float | None
) -> dict[str, Any]:
    low, mid, high = int(estimate["ho3_low"]), int(estimate["ho3_mid"]), int(estimate["ho3_high"])
    short = f"About {money(about(low))} to {money(about(high))} USD each year (estimate)."
    note = _range_note(state, k_area)
    if state == "UT":
        mid_text = f"Median carrier price, 2025 Taylorsville sample, scaled: {money(mid)} USD (estimate)."
    else:
        mid_text = f"State average (2023, trend-adjusted): {money(mid)} USD (estimate)."
    return {
        "shown": True,
        "role": "second" if view.primary == "redfin" else "primary",
        "low": low,
        "mid": mid,
        "high": high,
        "range_short": short,
        "range_note": note,
        "range_text": f"{short} {note}",
        "mid_text": mid_text,
    }


def _flood_view(estimate: Mapping[str, Any] | None, context: Mapping[str, Any] | None) -> dict[str, Any]:
    inputs = (estimate or {}).get("inputs") or {}
    ctx = context or {}
    zone = inputs.get("flood_zone") if estimate else ctx.get("flood_zone")
    group = inputs.get("zone_group") if estimate else ins.zone_group(zone)
    factor = inputs.get("flood_factor") if estimate else ctx.get("flood_factor")
    if estimate:
        required = bool(estimate.get("flood_required"))
    else:
        required = group == "A" or ctx.get("flood_sfha") is True
    low = estimate.get("flood_low") if estimate else None
    mid = estimate.get("flood_mid") if estimate else None
    high = estimate.get("flood_high") if estimate else None
    source = estimate.get("flood_source") if estimate else None
    value_text = None
    note = None
    if source == "floodinfo" and low is not None and high is not None:
        span = f"{money(low)} to {money(high)} USD each year"
        value_text = f"{span} (First Street estimate, unit not confirmed)"
        note = FLOOD_INFO_NOTE
    elif source == "openfema" and low is not None and high is not None:
        middle = f", median {money(mid)}" if mid is not None else ""
        value_text = f"{money(low)} to {money(high)} USD each year{middle} (existing policies in the county)"
        note = FLOOD_POLICY_NOTE
    required_text = None
    if required:
        required_text = f"Required by lender (zone {zone})" if zone else "Required by lender"
    return {
        "text": FLOOD_NOT_INCLUDED,
        "value_text": value_text,
        "note": note,
        "required": required,
        "required_text": required_text,
        "low": low,
        "mid": mid,
        "high": high,
        "source": source,
        "zone": zone,
        "zone_group": group,
        "flood_factor": factor,
    }


def _detail_view(estimate: Mapping[str, Any] | None, source_urls: Mapping[str, str | None]) -> dict[str, Any]:
    inputs = (estimate or {}).get("inputs") or {}
    factors = [
        {
            "key": f.get("key"),
            "label": FACTOR_LABELS.get(str(f.get("key")), str(f.get("key"))),
            "value": _float(f.get("value")),
            "applies_to": f.get("applies_to"),
        }
        for f in inputs.get("factors") or []
        if isinstance(f, Mapping)
    ]
    keys = ("C", "C_basis", "N", "N_ref", "S", "T_ID", "column", "construction", "construction_basis")
    more = ("year_built", "pool", "roof_age", "wildfire")
    return {
        "sources": [{"key": key, "name": name, "url": source_urls.get(key)} for key, name in SOURCES],
        "reference_scenario": REFERENCE_SCENARIO,
        "assumptions": list(ASSUMPTIONS),
        "factors": factors,
        "inputs": {k: inputs[k] for k in (*keys, *more) if k in inputs},
        "notes": [n for n in inputs.get("notes") or [] if isinstance(n, str)],
    }


def insurance_view(
    estimate: Mapping[str, Any] | None,
    *,
    county_fips: str | None,
    area: Mapping[str, Any] | None,
    redfin_estimate: int | None,
    context: Mapping[str, Any] | None = None,
    quotes: Sequence[Mapping[str, Any]] = (),
    source_urls: Mapping[str, str | None] | None = None,
    quote_count: int | None = None,
    include_quotes: bool = True,
) -> dict[str, Any]:
    """Return the insurance part of the view (design section 6.6).

    estimate is one row of core.insurance_estimate as a mapping, or None when no row exists.
    area is the stored calibration of the county (setting insurance.calibration), or None.
    redfin_estimate is the value of core.listing_detail. The view uses it when the row has no value.
    quote_count is the number of visible quotes. The default is the length of quotes.
    include_quotes False gives a view with no key "quotes". The MCP tool uses this form.
    """
    inputs = (estimate or {}).get("inputs") or {}
    state_code = ins.STATE_OF_COUNTY.get(county_fips or "")
    calibrated_area = bool(area) and area.get("state") == "calibrated"  # type: ignore[union-attr]
    redfin = estimate.get("redfin_estimate") if estimate else None
    if redfin is None:
        redfin = redfin_estimate
    redfin = int(redfin) if redfin is not None else None
    k_area = _float(estimate.get("k_area")) if estimate else None

    status = inputs.get("status") if estimate else "not_calculated"
    has_values = bool(estimate) and status == "ok" and estimate.get("ho3_mid") is not None  # type: ignore[union-attr]
    if estimate and not has_values and status == "ok":
        status = "not_calculated"
    # The check of section 6.5 is valid only for values that have the calibration of the area.
    pending = bool(has_values and estimate and _recalculation_pending(estimate, area))
    rule = area.get("rule") if calibrated_area and area and not pending else None
    view = cal.listing_view(rule if isinstance(rule, int) else None, has_redfin=redfin is not None)
    status_line = cal.status_text(area)
    if pending:
        status_line = f"{status_line}. {RECALCULATION_PENDING}"

    model = None
    if has_values and estimate and view.show_model and state_code:
        model = _model_view(estimate, state_code, view, k_area)
    if not has_values:
        primary, label, headline = None, None, NO_ESTIMATE
    elif view.primary == "quotes":
        primary, label, headline = "quotes", view.label, MODEL_NOT_USED
    elif view.primary == "redfin":
        primary, label, headline = "redfin", view.label, redfin_text(redfin)
    else:
        primary, label = "model", view.label
        headline = model["range_short"] if model else NO_ESTIMATE

    if estimate and estimate.get("earthquake_note"):
        quake = str(estimate["earthquake_note"])
    elif state_code and context:
        quake = ins.earthquake_note(
            state_code, context.get("liquefaction_class"), context.get("fault_rupture_zone")
        )
    else:
        quake = ins.EARTHQUAKE_NOT_INCLUDED
    out = {
        "title": TITLE,
        "state": status,
        "primary": primary,
        "label": label,
        "headline": headline,
        "model": model,
        "status": status_line,
        "recalculation_pending": pending,
        "calibrated": bool(estimate.get("calibrated")) if estimate else False,
        "k_area": k_area,
        "redfin": {
            "amount": redfin,
            "text": redfin_text(redfin),
            "role": "primary" if has_values and view.primary == "redfin" else "second",
        },
        "flood": _flood_view(estimate, context),
        "earthquake": {"text": quake},
        "quote_count": len(quotes) if quote_count is None else int(quote_count),
        "quotes": [dict(q) for q in quotes],
        "detail": _detail_view(estimate, source_urls or {}),
        "method_version": estimate.get("method_version") if estimate else None,
        "computed_at": _iso(estimate.get("computed_at")) if estimate else None,
    }
    if not include_quotes:
        del out["quotes"]
    return out


def tax_view(raw: Mapping[str, Any], county_fips: str | None) -> dict[str, Any]:
    """Return the two tax lines of design section 5.4 from the result of tax.estimate_for_listing()."""
    paid = raw.get("current_owner")
    if paid:
        amount = _float(paid.get("amount"))
        usd = int(Decimal(str(paid["amount"])).quantize(Decimal(1), rounding=ROUND_HALF_UP))
        current = {"text": f"{paid['label']}: {money(usd)} USD", "year": paid.get("year"), "amount": amount}
    else:
        current = {"text": TAX_HISTORY_NOT_AVAILABLE, "year": None, "amount": None}
    new = dict(raw.get("new_owner") or {})
    if new.get("status") == "ok" and new.get("amount_usd") is not None:
        value = f"{money(new['amount_usd'])} USD"
    elif new.get("status") == "rate_not_available":
        value = tax.RATE_NOT_AVAILABLE
    else:
        value = "not available"
    keys = (
        "status", "amount_usd", "market_value", "exemption", "taxable_value", "rate", "rate_year",
        "rate_source", "rate_source_url", "district_code", "rule_year", "rule_verified", "formula",
        "message", "notes",
    )  # fmt: skip
    new_owner = {k: new.get(k) for k in keys}
    new_owner["text"] = f"{tax.LABEL}: {value}"
    link = TREASURER_LINKS.get(county_fips or "")
    return {
        "current_owner": current,
        "new_owner": new_owner,
        "treasurer": {"name": link[0], "url": link[1]} if link else None,
    }


# ------------------------------------------------------------------------------------------ database part

_LISTING_SQL = """
SELECT l.id, l.address_line, l.city, l.state, l.county,
       d.listing_id IS NOT NULL AS has_detail, d.insurance_estimate, d.parcel_apn, d.fetched_at,
       c.listing_id IS NOT NULL AS has_context, c.parcel_match, c.flood_zone, c.flood_zone_subtype,
       c.flood_sfha, c.flood_factor, c.wui_flag, c.liquefaction_class, c.fault_rupture_zone,
       c.fault_distance_m, c.nri_wildfire_rating, c.nri_risk_rating, c.trax_station_m,
       c.frontrunner_station_m, c.hazards_at,
       p.id AS parcel_id, p.county_fips, p.apn_raw, p.tax_year, p.market_value, p.taxable_value,
       p.year_built AS parcel_year_built, p.building_sqft, p.fetched_at AS parcel_fetched_at
  FROM core.listing l
  LEFT JOIN core.listing_detail d ON d.listing_id = l.id
  LEFT JOIN core.listing_context c ON c.listing_id = l.id
  LEFT JOIN core.parcel p ON p.id = c.parcel_id
 WHERE l.id = %s AND l.hidden_at IS NULL
"""
#: The newest estimate of the listing: the highest model version.
_ESTIMATE_SQL = """
SELECT method_version, computed_at, ho3_low, ho3_mid, ho3_high, flood_low, flood_mid, flood_high,
       flood_required, flood_source, earthquake_note, redfin_estimate, inputs, calibrated, k_area
  FROM core.insurance_estimate
 WHERE listing_id = %s
 ORDER BY split_part(method_version, '.', 1)::int DESC, split_part(method_version, '.', 2)::int DESC
 LIMIT 1
"""
_QUOTES_SQL = """
SELECT id, line, carrier, quoted_on, dwelling_limit, deductible, liability_limit, premium
  FROM core.insurance_quote
 WHERE listing_id = %s AND hidden_at IS NULL
 ORDER BY quoted_on DESC, id DESC
 LIMIT %s
"""
_QUOTE_COUNT_SQL = (
    "SELECT count(*) AS n FROM core.insurance_quote WHERE listing_id = %s AND hidden_at IS NULL"
)
_SOURCES_SQL = """
SELECT 'naic' AS key, min(source_url) AS url FROM ref.insurance_band WHERE version = %(v)s
UNION ALL
SELECT 'openfema', min(source_url) FROM ref.flood_policy_cost WHERE version = %(v)s
UNION ALL
SELECT 'utah_table', min(source_url) FROM ref.insurance_param
 WHERE version = %(v)s AND key = 'ut_taylorsville_brick_median'
UNION ALL
SELECT 'icc', min(source_url) FROM ref.insurance_param WHERE version = %(v)s AND key = 'icc_cost_per_sqft'
"""
_LINKS_SQL = """
SELECT a.name AS area_name, c.kind, c.url, c.search_url, c.software, c.verified, c.public_search
  FROM core.listing l
  JOIN core.area a ON ST_Covers(a.geom, l.geom) AND a.kind IN ('city', 'township', 'county')
  JOIN core.city_link c ON c.area_id = a.id AND c.kind = ANY (%(kinds)s)
 WHERE l.id = %(id)s
 ORDER BY (a.kind = 'county'), ST_Area(a.geom), array_position(%(kinds)s, c.kind)
"""


def _cut(value: Any, limit: int) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _meters(value: Any) -> int | None:
    number = _float(value)
    return None if number is None else int(round(number))


async def load(
    conn: AsyncConnection, listing_id: int, *, include_quotes: bool = True
) -> dict[str, Any] | None:
    """Return the property context view of one visible listing, or None when no such listing exists.

    include_quotes False reads no quote row. The view then has the number of quotes only.

    The function reads stored rows only. It sends no request, writes no row and queues no job.
    conn is a connection of the role scout_app.
    """
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(_LISTING_SQL, (listing_id,))
        row = await cur.fetchone()
        if row is None:
            return None
        await cur.execute(_ESTIMATE_SQL, (listing_id,))
        estimate = await cur.fetchone()
        await cur.execute(_QUOTE_COUNT_SQL, (listing_id,))
        quote_count = int((await cur.fetchone() or {}).get("n") or 0)
        quote_rows: list[dict[str, Any]] = []
        if include_quotes:
            await cur.execute(_QUOTES_SQL, (listing_id, MAX_QUOTES))
            quote_rows = await cur.fetchall()
        source_urls: dict[str, str | None] = {}
        if estimate is not None:
            await cur.execute(_SOURCES_SQL, {"v": estimate["method_version"]})
            source_urls = {r["key"]: r["url"] for r in await cur.fetchall()}
        kinds = list(PERMIT_LINK_KINDS)
        await cur.execute(_LINKS_SQL, {"kinds": kinds, "id": listing_id})
        link_rows = await cur.fetchall()

    inputs = (estimate or {}).get("inputs") or {}
    fips = inputs.get("county_fips") or ins.county_of(row["county_fips"], row["state"], row["county"])
    stored = await cal.load_calibration(conn)
    area = (stored or {}).get("areas", {}).get(fips) if fips else None
    context = dict(row) if row["has_context"] else None
    quotes = [
        {
            "id": int(q["id"]),
            "line": q["line"],
            "carrier": _cut(q["carrier"], 100),
            "quoted_on": _iso(q["quoted_on"]),
            "dwelling_limit": q["dwelling_limit"],
            "deductible": q["deductible"],
            "liability_limit": q["liability_limit"],
            "premium": _float(q["premium"]),
        }
        for q in quote_rows
    ]
    insurance = insurance_view(
        estimate,
        county_fips=fips,
        area=area if isinstance(area, Mapping) else None,
        redfin_estimate=row["insurance_estimate"],
        context=context,
        quotes=quotes,
        source_urls=source_urls,
        quote_count=quote_count,
        include_quotes=include_quotes,
    )
    raw_tax = await tax.estimate_for_listing(conn, listing_id)

    hazards = None
    transit = None
    if context is not None:
        hazards = {
            "flood_zone": _cut(row["flood_zone"], 20),
            "flood_zone_subtype": _cut(row["flood_zone_subtype"], 100),
            "flood_sfha": row["flood_sfha"],
            "flood_factor": row["flood_factor"],
            "wildfire_boundary": row["wui_flag"],
            "liquefaction_class": row["liquefaction_class"],
            "fault_rupture_zone": row["fault_rupture_zone"],
            "fault_distance_m": _meters(row["fault_distance_m"]),
            "nri_wildfire_rating": row["nri_wildfire_rating"],
            "nri_risk_rating": row["nri_risk_rating"],
            "computed_at": _iso(row["hazards_at"]),
        }
        transit = {
            "trax_station_m": _meters(row["trax_station_m"]),
            "frontrunner_station_m": _meters(row["frontrunner_station_m"]),
        }
    apn = row["apn_raw"] or row["parcel_apn"]
    parcel = {
        "apn": _cut(apn, 40),
        "apn_source": "parcel_layer" if row["apn_raw"] else ("listing_detail" if apn else None),
        "match": row["parcel_match"],
        "county_fips": row["county_fips"],
        "tax_year": row["tax_year"],
        "market_value": row["market_value"],
        "taxable_value": row["taxable_value"],
        "year_built": row["parcel_year_built"],
        "building_sqft": row["building_sqft"],
        "fetched_at": _iso(row["parcel_fetched_at"]),
    }
    return {
        "listing_id": int(row["id"]),
        "has_detail": bool(row["has_detail"]),
        "detail_fetched_at": _iso(row["fetched_at"]),
        "insurance": insurance,
        "tax": tax_view(raw_tax, fips),
        "hazards": hazards,
        "transit": transit,
        "parcel": parcel,
        "permit_links": [
            {
                "area_name": r["area_name"],
                "kind": r["kind"],
                "url": r["url"],
                "search_url": r["search_url"],
                "software": r["software"],
                "verified": bool(r["verified"]),
                "public_search": r["public_search"],
            }
            for r in link_rows
        ],
    }
