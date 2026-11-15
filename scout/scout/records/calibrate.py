"""Quote entry and calibration of the insurance model (work package PC-8).

Source: subsystem-property-context.md sections 6.4 and 6.5.

Calibration (section 6.4, step 6):
- An area is one county of the model: Salt Lake County (49035), Utah County for Lehi (49049) and
  Ada County (16001).
- For each area with 3 or more HO-3 quotes:
  k_area = median( (premium / dwelling_limit) / (model_mid / C) ).
  model_mid and C are the values of the model of PC-7 with no calibration factor.
- The ratio compares the premium for each 1,000 USD of coverage.
  A different dwelling limit does not change it.

Check (section 6.5), when an area has 3 or more HO-3 quotes:
1. For each quote, calculate k_area from the other quotes only (leave one out).
2. Model error of the quote: |k_others x model_mid - premium| / premium.
3. Redfin error of the quote: |redfin_estimate - premium| / premium. Only a quote of a listing with a
   stored Redfin estimate has this error.

Rules, in this order. The first rule that is true selects the result:
1. Both median errors are more than 35 %: show only the real quotes and the fallback values
   ("low confidence").
2. The Redfin error is lower than the model error for most quotes: Redfin is the primary value.
   The model range is the second value.
3. The median model error is 35 % or less: the model is the primary value.
4. Else: the model range with the label "low confidence".

Storage:
- ops.setting key insurance.k_area: {"<county fips>": k}. scout.records.insurance reads it (PC-7).
- ops.setting key insurance.calibration: the status and the rule of each area. The panel of PC-9 reads it.
- Only the role scout_app can write ops.setting. Thus the app calculates, not the worker.
- The daily job insurance.estimate applies a new factor to the stored estimates.

The functions of the first part are pure. No function sends a request.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Any, Literal

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from scout.core import changesets
from scout.records import insurance as ins

if TYPE_CHECKING:
    from psycopg import AsyncConnection

log = logging.getLogger(__name__)

#: Setting that holds the status and the rule of each area (this module writes it, PC-9 reads it).
CALIBRATION_SETTING = "insurance.calibration"
K_AREA_SETTING = ins.K_AREA_SETTING
QUOTE_TABLE = "core.insurance_quote"

#: An area needs this number of HO-3 quotes (design section 6.4, step 6).
MIN_QUOTES = 3
#: Error limit of the rules of section 6.5. A design value.
ERROR_LIMIT = Decimal("0.35")
#: Range of a calibration factor that scout.records.insurance.k_area_of_setting accepts.
K_MIN = Decimal("0.1")
K_MAX = Decimal(10)
_K_SCALE = Decimal("0.0001")

AREAS: tuple[str, ...] = tuple(ins.STATE_OF_COUNTY)
AREA_NAMES: Mapping[str, str] = {
    "49035": "Salt Lake County",
    "49049": "Lehi (Utah County)",
    "16001": "Ada County",
}

Primary = Literal["quotes", "redfin", "model"]
AreaState = Literal["not_calibrated", "calibrated", "k_out_of_range"]


# ------------------------------------------------------------------------------------------ pure part


@dataclass(frozen=True)
class QuotePoint:
    """One HO-3 quote with the model values of its listing.

    model_mid and coverage are the middle value and C of the model with no calibration factor.
    redfin_estimate is None when the listing has no stored Redfin estimate.
    """

    quote_id: int
    listing_id: int
    premium: Decimal
    dwelling_limit: Decimal
    model_mid: Decimal
    coverage: Decimal
    redfin_estimate: Decimal | None = None
    quoted_on: date | None = None

    def __post_init__(self) -> None:
        for name in ("premium", "dwelling_limit", "model_mid", "coverage"):
            if not getattr(self, name) > 0:
                raise ValueError(f"The value {name} of a quote point must be more than 0.")

    @property
    def ratio(self) -> Decimal:
        """Return (premium / dwelling_limit) / (model_mid / C)."""
        return (self.premium / self.dwelling_limit) / (self.model_mid / self.coverage)


@dataclass(frozen=True)
class QuoteCheck:
    """The leave-one-out result of one quote (section 6.5, steps 1 to 3)."""

    quote_id: int
    ratio: Decimal
    k_others: Decimal
    model_value: Decimal
    model_error: Decimal
    redfin_error: Decimal | None = None


@dataclass(frozen=True)
class Decision:
    """The rule of section 6.5 that selects the primary value of an area."""

    rule: int
    primary: Primary
    low_confidence: bool
    median_model_error: Decimal
    median_redfin_error: Decimal | None
    quotes: int
    redfin_quotes: int
    redfin_wins: int


@dataclass(frozen=True)
class ListingView:
    """What the panel shows for one listing. label is None, "low confidence" or "second value"."""

    primary: Primary
    label: str | None
    show_model: bool


@dataclass(frozen=True)
class AreaCalibration:
    """The calibration result of one area."""

    state: AreaState
    quotes: int
    k_area: Decimal | None = None
    decision: Decision | None = None
    checks: tuple[QuoteCheck, ...] = ()
    last_quote_on: date | None = None
    skipped: Mapping[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        """Return the stored form of the area (JSON values only)."""
        d = self.decision
        return {
            "state": self.state,
            "quotes": self.quotes,
            "k_area": float(self.k_area) if self.k_area is not None else None,
            "last_quote_on": self.last_quote_on.isoformat() if self.last_quote_on else None,
            "rule": d.rule if d else None,
            "primary": d.primary if d else None,
            "low_confidence": d.low_confidence if d else None,
            "median_model_error": _num(d.median_model_error) if d else None,
            "median_redfin_error": _num(d.median_redfin_error) if d else None,
            "redfin_quotes": d.redfin_quotes if d else 0,
            "redfin_wins": d.redfin_wins if d else 0,
            "checks": [
                {
                    "quote_id": c.quote_id,
                    "ratio": _num(c.ratio),
                    "k_others": _num(c.k_others),
                    "model_value": _num(c.model_value),
                    "model_error": _num(c.model_error),
                    "redfin_error": _num(c.redfin_error),
                }
                for c in self.checks
            ],
            "skipped": dict(self.skipped),
        }


def _num(value: Decimal | None) -> float | None:
    """Return a JSON number with 4 decimal places."""
    if value is None:
        return None
    return float(value.quantize(_K_SCALE, rounding=ROUND_HALF_UP))


def median_of(values: Iterable[Decimal]) -> Decimal:
    """Return the median. An even count gives the mean of the two middle values."""
    ordered = sorted(values)
    if not ordered:
        raise ValueError("The median needs one value or more.")
    half = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[half]
    return (ordered[half - 1] + ordered[half]) / 2


def k_area(points: Sequence[QuotePoint]) -> Decimal | None:
    """Return the median of the ratios (section 6.4, step 6). Return None for fewer than 3 quotes."""
    if len(points) < MIN_QUOTES:
        return None
    return median_of(p.ratio for p in points)


def leave_one_out(points: Sequence[QuotePoint]) -> list[QuoteCheck]:
    """Return the check of each quote. k_others comes from the other quotes only."""
    if len(points) < MIN_QUOTES:
        raise ValueError(f"The check needs {MIN_QUOTES} quotes or more.")
    ratios = [p.ratio for p in points]
    out: list[QuoteCheck] = []
    for i, p in enumerate(points):
        k = median_of(r for j, r in enumerate(ratios) if j != i)
        value = k * p.model_mid
        redfin = None
        if p.redfin_estimate is not None:
            redfin = abs(p.redfin_estimate - p.premium) / p.premium
        out.append(
            QuoteCheck(
                quote_id=p.quote_id,
                ratio=ratios[i],
                k_others=k,
                model_value=value,
                model_error=abs(value - p.premium) / p.premium,
                redfin_error=redfin,
            )
        )
    return out


def select_rule(checks: Sequence[QuoteCheck]) -> Decision:
    """Apply the rules of section 6.5 in their order. The first rule that is true selects the result.

    - "Both median errors" needs a Redfin error. With no Redfin error, rule 1 is false.
    - "Most quotes" means more than half of all quotes of the check. An equal error is not lower.
    """
    if not checks:
        raise ValueError("The rules need one check or more.")
    model = median_of(c.model_error for c in checks)
    redfin_errors = [c.redfin_error for c in checks if c.redfin_error is not None]
    redfin = median_of(redfin_errors) if redfin_errors else None
    wins = sum(1 for c in checks if c.redfin_error is not None and c.redfin_error < c.model_error)
    rule: int
    primary: Primary
    if redfin is not None and model > ERROR_LIMIT and redfin > ERROR_LIMIT:
        rule, primary, low = 1, "quotes", True
    elif wins * 2 > len(checks):
        rule, primary, low = 2, "redfin", False
    elif model <= ERROR_LIMIT:
        rule, primary, low = 3, "model", False
    else:
        rule, primary, low = 4, "model", True
    return Decision(
        rule=rule,
        primary=primary,
        low_confidence=low,
        median_model_error=model,
        median_redfin_error=redfin,
        quotes=len(checks),
        redfin_quotes=len(redfin_errors),
        redfin_wins=wins,
    )


def calibrate_area(points: Sequence[QuotePoint], skipped: Mapping[str, int] | None = None) -> AreaCalibration:
    """Return the factor and the rule of one area from its HO-3 quotes."""
    skipped = dict(skipped or {})
    dates = [p.quoted_on for p in points if p.quoted_on is not None]
    last = max(dates) if dates else None
    k = k_area(points)
    if k is None:
        return AreaCalibration("not_calibrated", len(points), last_quote_on=last, skipped=skipped)
    k = k.quantize(_K_SCALE, rounding=ROUND_HALF_UP)
    if not K_MIN <= k <= K_MAX:
        # The model ignores such a factor. A value this far from 1 shows an input error.
        return AreaCalibration("k_out_of_range", len(points), last_quote_on=last, skipped=skipped)
    checks = leave_one_out(points)
    return AreaCalibration(
        "calibrated",
        len(points),
        k_area=k,
        decision=select_rule(checks),
        checks=tuple(checks),
        last_quote_on=last,
        skipped=skipped,
    )


def listing_view(rule: int | None, *, has_redfin: bool) -> ListingView:
    """Return the primary value and the label of one listing for the rule of its area.

    rule None means that the area has no check. The model is then the primary value.
    """
    if rule == 1:
        return ListingView("quotes", "low confidence", False)
    if rule == 2:
        if has_redfin:
            return ListingView("redfin", None, True)
        return ListingView("model", "second value", True)
    if rule == 4:
        return ListingView("model", "low confidence", True)
    return ListingView("model", None, True)


def status_text(area: Mapping[str, Any] | None) -> str:
    """Return the status line of design section 6.6 from the stored form of an area."""
    if not area or area.get("state") != "calibrated":
        return "Not calibrated"
    month = str(area.get("last_quote_on") or "")[:7]
    text = f"Calibrated with {area.get('quotes')} quotes"
    return f"{text}, {month}" if month else text


def k_area_setting_value(areas: Mapping[str, AreaCalibration]) -> dict[str, float]:
    """Return the value of the setting insurance.k_area: one factor for each calibrated county."""
    return {
        fips: float(a.k_area)
        for fips, a in sorted(areas.items())
        if a.state == "calibrated" and a.k_area is not None
    }


# ------------------------------------------------------------------------------------------ database part

_QUOTES_SQL = """
SELECT q.id, q.listing_id, q.carrier, q.quoted_on, q.line, q.dwelling_limit, q.deductible, q.liability_limit,
       q.premium, q.note, q.created_at, q.created_by, q.hidden_at IS NOT NULL AS hidden,
       l.address_line, l.city, l.state
  FROM core.insurance_quote q
  JOIN core.listing l ON l.id = q.listing_id
 ORDER BY q.quoted_on DESC, q.id DESC
 LIMIT %s
"""
MAX_QUOTES = 500


@dataclass(frozen=True)
class QuoteUse:
    """How the calibration uses one quote row. reason is None when the quote is a point of its area."""

    county_fips: str | None
    reason: str | None
    ratio: Decimal | None = None


@dataclass
class Snapshot:
    """The quotes, the points of each area and the calibration of each area at one time."""

    quotes: list[dict[str, Any]]
    uses: dict[int, QuoteUse]
    areas: dict[str, AreaCalibration]
    method_version: str


async def read_quotes(conn: AsyncConnection) -> list[dict[str, Any]]:
    """Return the quote rows with the address of each listing. Newest quote first."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(_QUOTES_SQL, (MAX_QUOTES,))
        return list(await cur.fetchall())


async def snapshot(conn: AsyncConnection) -> Snapshot:
    """Read the quotes and calculate the calibration of each area. Send no request. Write no row.

    A quote is a point of its area only when all of these conditions are true:
    - Its line is ho3, it is not hidden and it has a dwelling limit.
    - The county of its listing is a county of the model.
    - The model gives an HO-3 value for its listing.
    """
    quotes = await read_quotes(conn)
    model = await ins.load_model(conn)
    usable = [q for q in quotes if q["line"] == "ho3" and not q["hidden"] and q["dwelling_limit"]]
    listing_ids = sorted({int(q["listing_id"]) for q in usable})
    inputs = {i.listing_id: i for i in await ins.read_inputs(conn, listing_ids)} if listing_ids else {}
    uses: dict[int, QuoteUse] = {}
    points: dict[str, list[QuotePoint]] = {fips: [] for fips in AREAS}
    skipped: dict[str, dict[str, int]] = {fips: {} for fips in AREAS}
    for q in quotes:
        qid = int(q["id"])
        if q["line"] != "ho3":
            uses[qid] = QuoteUse(None, "not_ho3")
            continue
        item = inputs.get(int(q["listing_id"]))
        fips = item.inputs.county_fips if item and item.inputs else None
        if q["hidden"]:
            uses[qid] = QuoteUse(fips, "hidden")
            continue
        if item is None or item.inputs is None or fips is None:
            uses[qid] = QuoteUse(None, "county_not_known")
            continue
        # The ratio uses the model with no calibration factor.
        est = ins.estimate(dataclasses.replace(item.inputs, k_area=None), model)
        exact = est.inputs.get("exact")
        if est.inputs.get("status") != "ok" or not exact or not exact.get("mid"):
            uses[qid] = QuoteUse(fips, "no_model_value")
            skipped[fips]["no_model_value"] = skipped[fips].get("no_model_value", 0) + 1
            continue
        redfin = item.inputs.redfin_estimate
        point = QuotePoint(
            quote_id=qid,
            listing_id=int(q["listing_id"]),
            premium=Decimal(q["premium"]),
            dwelling_limit=Decimal(q["dwelling_limit"]),
            model_mid=Decimal(str(exact["mid"])),
            coverage=Decimal(str(est.inputs["C"])),
            redfin_estimate=Decimal(redfin) if redfin else None,
            quoted_on=q["quoted_on"],
        )
        points[fips].append(point)
        uses[qid] = QuoteUse(fips, None, point.ratio)
    areas = {
        fips: calibrate_area(sorted(points[fips], key=lambda p: p.quote_id), skipped[fips]) for fips in AREAS
    }
    return Snapshot(quotes=quotes, uses=uses, areas=areas, method_version=model.version)


def calibration_value(snap: Snapshot) -> dict[str, Any]:
    """Return the value of the setting insurance.calibration."""
    return {
        "method_version": snap.method_version,
        "min_quotes": MIN_QUOTES,
        "error_limit": float(ERROR_LIMIT),
        "areas": {
            fips: {"name": AREA_NAMES[fips], "status": status_text(a.as_dict()), **a.as_dict()}
            for fips, a in snap.areas.items()
        },
    }


_SETTING_SQL = "SELECT value, updated_at, updated_by FROM ops.setting WHERE key = %s"
_SET_SQL = """
INSERT INTO ops.setting (key, value, updated_by) VALUES (%s, %s, %s)
ON CONFLICT (key) DO UPDATE
   SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by, updated_at = now()
"""


async def _setting(conn: AsyncConnection, key: str) -> tuple[Any, Any, Any]:
    cur = await conn.execute(_SETTING_SQL, (key,))
    row = await cur.fetchone()
    return (row[0], row[1], row[2]) if row else (None, None, None)


async def load_calibration(conn: AsyncConnection) -> dict[str, Any] | None:
    """Return the stored value of the setting insurance.calibration, with the time of its last change."""
    value, at, by = await _setting(conn, CALIBRATION_SETTING)
    if not isinstance(value, Mapping) or not isinstance(value.get("areas"), Mapping):
        return None
    return {**value, "computed_at": at, "computed_by": by}


def is_stale(stored: Mapping[str, Any] | None, snap: Snapshot) -> bool:
    """Return True when the stored calibration differs from the calibration of the current quotes."""
    current = calibration_value(snap)
    if stored is None:
        # No stored value is the same as "no area has a quote".
        return any(a.quotes for a in snap.areas.values())
    return any(stored.get(key) != current[key] for key in current)


# First key of the two-key advisory locks of this module. The text "SCIC" as a number.
LOCK_NS = 0x53434943
_CALIBRATION_LOCK = 1
_ENTRY_LOCK = 2
_LOCK_SQL = "SELECT pg_advisory_xact_lock(%s, %s)"


class DuplicateQuote(ValueError):
    """A quote with the same listing, carrier, date and line exists and is not hidden."""

    def __init__(self, quote_id: int) -> None:
        super().__init__(
            f"Quote {quote_id} has the same listing, carrier, date and line. Hide it or edit it."
        )
        self.quote_id = quote_id


async def take_calibration_lock(conn: AsyncConnection) -> None:
    """Wait for the calibration lock. The lock stays until the transaction of the connection ends.

    The lock needs no row. Thus it also works before the first calculation, when ops.setting has no row.
    """
    await conn.execute(_LOCK_SQL, (LOCK_NS, _CALIBRATION_LOCK))


async def recalculate(conn: AsyncConnection, actor: str) -> Snapshot:
    """Calculate the calibration of each area and store both settings. The caller commits.

    The setting insurance.k_area changes only when a factor changes. The estimate job of PC-7 calculates
    each estimate again after a change of this setting.
    The connection needs the role scout_app (write grant on ops.setting).
    Call this function with no open transaction. Then the snapshot sees each quote that is committed.
    """
    changesets.check_actor(actor)
    async with conn.transaction():
        # Take the lock first. Then read the quotes. Thus the calculation that writes last has the newest
        # quotes, and two calculations at the same time cannot store an old snapshot over a new one.
        await take_calibration_lock(conn)
        snap = await snapshot(conn)
        k_new = k_area_setting_value(snap.areas)
        k_old, _, _ = await _setting(conn, K_AREA_SETTING)
        if k_old != k_new and not (k_old is None and not k_new):
            await conn.execute(_SET_SQL, (K_AREA_SETTING, Jsonb(k_new), actor))
            log.info("The calibration changed the factors. Calibrated counties: %s.", sorted(k_new))
        new = calibration_value(snap)
        old, _, _ = await _setting(conn, CALIBRATION_SETTING)
        if old != new:
            await conn.execute(_SET_SQL, (CALIBRATION_SETTING, Jsonb(new), actor))
    return snap


async def listing_exists(conn: AsyncConnection, listing_id: int) -> bool:
    cur = await conn.execute("SELECT 1 FROM core.listing WHERE id = %s", (listing_id,))
    return await cur.fetchone() is not None


_DUPLICATE_SQL = """
SELECT id FROM core.insurance_quote
 WHERE listing_id = %s AND line = %s AND quoted_on = %s
   AND lower(btrim(carrier)) = lower(btrim(%s))
   AND hidden_at IS NULL AND id IS DISTINCT FROM %s
 ORDER BY id LIMIT 1
"""


async def _check_duplicate(conn: AsyncConnection, values: Mapping[str, Any], own_id: int | None) -> None:
    """Raise DuplicateQuote when a different quote that is not hidden has the same key values.

    The entry lock makes two entries at the same time run one after the other. Call in a transaction.
    """
    await conn.execute(_LOCK_SQL, (LOCK_NS, _ENTRY_LOCK))
    cur = await conn.execute(
        _DUPLICATE_SQL,
        (values["listing_id"], values["line"], values["quoted_on"], values["carrier"], own_id),
    )
    row = await cur.fetchone()
    if row is not None:
        raise DuplicateQuote(int(row[0]))


async def add_quote(conn: AsyncConnection, values: Mapping[str, Any], user_id: int) -> dict[str, Any]:
    """Insert one quote as one change set (origin explorer). Return the quote id and the change set id.

    Raise DuplicateQuote when a quote with the same listing, carrier, date and line shows. A duplicate
    HO-3 quote counts two times in the median and in the minimum of 3 quotes.
    The caller commits and then calls recalculate().
    """
    actor = changesets.user_actor(user_id)
    cs = changesets.create(conn, actor, "explorer", route="explorer.insurance_quote.add")
    async with conn.transaction():
        await _check_duplicate(conn, values, None)
        key = await cs.insert(QUOTE_TABLE, values)
    return {"id": int(key["id"]), "change_set_id": cs.id}


async def set_quote_hidden(conn: AsyncConnection, quote_id: int, user_id: int, hide: bool) -> dict[str, Any]:
    """Hide or show one quote as one change set. The calibration ignores a hidden quote.

    Raise DuplicateQuote when the quote to show has the key values of a quote that shows.
    """
    actor = changesets.user_actor(user_id)
    route = "explorer.insurance_quote.hide" if hide else "explorer.insurance_quote.unhide"
    cs = changesets.create(conn, actor, "explorer", route=route)
    async with conn.transaction():
        key = {"id": quote_id}
        if not hide:
            cur = await conn.execute(
                "SELECT listing_id, line, quoted_on, carrier FROM core.insurance_quote"
                " WHERE id = %s AND hidden_at IS NOT NULL",
                (quote_id,),
            )
            row = await cur.fetchone()
            if row is not None:
                names = ("listing_id", "line", "quoted_on", "carrier")
                await _check_duplicate(conn, dict(zip(names, row, strict=True)), quote_id)
        changed = await (cs.hide(QUOTE_TABLE, key) if hide else cs.unhide(QUOTE_TABLE, key))
    return {"id": quote_id, "change_set_id": cs.id, "changed": changed}
