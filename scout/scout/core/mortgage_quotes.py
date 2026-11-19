"""Public rate quotes for the "Get rates" button of the mortgage page (owner, 2026-11-18).

Sources, in the order of the table. Each one was checked on 2026-11-18 with one request through scout.egress:
1. Mountain America CU (provider macu-rates): https://www.macu.com/rates/home. Static HTML, table "New home
   purchase" (product, rate, APR). The tooltips assume a 740 credit score, $337,500 on $450,000 (75 % LTV),
   Salt Lake County. robots.txt allows the path. No website terms on automated access were found.
2. Pennymac, the current lender (provider pennymac-rates): https://www.pennymac.com/conventional-home-loans.
   The page holds schema.org JSON (id advertised-rates-schema) with each advertised purchase rate, APR, points
   and "Rates valid on" (740 credit, 80 % LTV). robots.txt allows the path. The terms do not name automated
   access.
3. America First CU (provider afcu-rates): https://www.americafirst.com/rates/loan-rates.html. Static HTML,
   tables "Current Rates" and "Government Rates" (product, rate, points, APR). robots.txt allows the path.
4. Optimal Blue mortgage indices through the FRED API (provider fred-api): daily rates of locked loans by
   credit band and LTV. FRED terms send automated use to the API, which needs a free key
   (SCOUT_FRED_API_KEY). With no key the source shows "needs key" and sends nothing. The keyless CSV is not
   used.
5. Freddie Mac PMMS (provider freddie-pmms): the weekly national average of scout.core.mortgage_rates.

Dropped: Mortgage News Daily (its terms forbid systematic retrieval), UCCU (HTTP 403 to the egress client),
CFPB (the API answers 404). Never a listing portal (CLAUDE.md section 3).

Lender rows are "lender advertised": they assume top credit and can include points.
The household estimate is the median of the matched sources: one best row per source, same term and loan type.
"""

from __future__ import annotations

import html
import json
import os
import re
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from scout.core import mortgage as m

ADVERTISED_NOTE = "Lender advertised: assumes top credit, may include points."


@dataclass(frozen=True)
class Source:
    key: str
    provider: str
    label: str
    url: str
    kind: str  # lender or index
    note: str = ""


SOURCES: tuple[Source, ...] = (
    Source(
        "macu",
        "macu-rates",
        "Mountain America CU (advertised)",
        "https://www.macu.com/rates/home",
        "lender",
        ADVERTISED_NOTE,
    ),
    Source(
        "pennymac",
        "pennymac-rates",
        "Pennymac (current lender, advertised)",
        "https://www.pennymac.com/conventional-home-loans",
        "lender",
        ADVERTISED_NOTE,
    ),
    Source(
        "afcu",
        "afcu-rates",
        "America First CU (advertised)",
        "https://www.americafirst.com/rates/loan-rates.html",
        "lender",
        ADVERTISED_NOTE,
    ),
    Source(
        "fred",
        "fred-api",
        "Optimal Blue index (FRED)",
        "https://fred.stlouisfed.org/",
        "index",
        "Daily rates of locked loans for our credit band and LTV. Source: Optimal Blue, retrieved from FRED.",
    ),
    Source(
        "pmms",
        "freddie-pmms",
        "Freddie Mac PMMS (weekly)",
        "https://www.freddiemac.com/pmms",
        "index",
        "National weekly average, about 20 % down and strong credit.",
    ),
)
BY_KEY = {s.key: s for s in SOURCES}
FRED_URL = "https://api.stlouisfed.org/fred/series/observations"
FRED_KEY_ENV = "SCOUT_FRED_API_KEY"
FRED_KEY_FILE_ENV = "SCOUT_FRED_API_KEY_FILE"
MAX_HTML_BYTES = 4 * 1024 * 1024
MAX_JSON_BYTES = 256 * 1024
TIMEOUT_S = 45.0


class QuoteError(RuntimeError):
    """The source gave no usable answer. The text holds no URL and no body."""


@dataclass
class Quote:
    source: str
    product: str
    loan_type: str
    term_years: int | None
    rate_pct: float
    apr_pct: float | None = None
    points: float | None = None
    as_of: str | None = None
    url: str = ""
    assumptions: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def row(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------- product names


_TERM = re.compile(r"(\d{2})[- ]?(?:year|yr)", re.I)
_PCT = re.compile(r"(\d{1,2}(?:\.\d{1,3})?)\s*%")


def product_kind(name: str) -> tuple[str | None, int | None]:
    """Return (loan type, term) of a product name, or (None, None) for a product that is not a plain purchase
    loan (ARM, balloon, construction, first-time-homebuyer programs, housing agency loans).
    """
    low = name.lower()
    if any(
        w in low
        for w in (
            "arm",
            "balloon",
            "construction",
            "first-time",
            "100%",
            "lot",
            "equity",
            "utah housing",
            "bridge",
            "interest only",
            "/1",
            "usda",
            "rural",
            "doctor",
            "physician",
        )
    ):
        return None, None
    term_m = _TERM.search(low)
    term = int(term_m.group(1)) if term_m else None
    if "fha" in low:
        kind = "fha"
    elif re.search(r"\bva\b", low):
        kind = "va"
    elif "jumbo" in low:
        kind = "jumbo"
    else:
        kind = "conventional"
    return kind, term


def _pct(text: str) -> float | None:
    found = _PCT.search(html.unescape(text))
    if not found:
        return None
    n = float(found.group(1))
    return n if 0 < n < 20 else None


def _plain(text: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split())


# ---------------------------------------------------------------- parsers


def parse_macu(page: str, *, today: date) -> list[Quote]:
    """Mountain America: the table under the heading "New home purchase"."""
    start = page.find("New home purchase")
    if start < 0:
        raise QuoteError("The Mountain America page has no purchase table.")
    end = page.find("</table>", start)
    table = page[start:end]
    credit = re.search(r"assumed credit score is (\d{3})", html.unescape(table))
    assumptions = f"Credit {credit.group(1)}, 75 % LTV, Salt Lake County" if credit else "Top credit"
    out: list[Quote] = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", table, re.S):
        cells = [_plain(c) for c in re.findall(r'<td class="titles">(.*?)</td>', row, re.S)]
        if len(cells) < 3:
            continue
        kind, term = product_kind(cells[0])
        rate, apr = _pct(cells[1]), _pct(cells[2])
        if kind is None or rate is None:
            continue
        out.append(
            Quote(
                "macu",
                cells[0],
                kind,
                term,
                rate,
                apr,
                None,
                today.isoformat(),
                BY_KEY["macu"].url,
                assumptions,
            )
        )
    if not out:
        raise QuoteError("The Mountain America page has no rate row.")
    return out


def parse_pennymac(page: str) -> list[Quote]:
    """Pennymac: the schema.org list with the id advertised-rates-schema."""
    m_ = re.search(r'<script[^>]*id="advertised-rates-schema"[^>]*>(.*?)</script>', page, re.S)
    if not m_:
        raise QuoteError("The Pennymac page has no advertised rates.")
    try:
        data = json.loads(m_.group(1))
    except ValueError:
        raise QuoteError("The Pennymac rates are not JSON.") from None
    out: list[Quote] = []
    seen: set[str] = set()
    for el in data.get("itemListElement") or []:
        item = el.get("item") if isinstance(el, Mapping) else None
        if not isinstance(item, Mapping):
            continue
        name = str(item.get("name") or "")
        if not name or name in seen:
            continue
        seen.add(name)
        kind, term = product_kind(name)
        rate = m._num((item.get("interestRate") or {}).get("value"), 0.001, 19.999)
        if kind is None or rate is None:
            continue
        points = m._num((item.get("additionalProperty") or {}).get("value"), 0, 10)
        valid = str((item.get("offers") or {}).get("validFrom") or "")[:10] or None
        desc = str(item.get("description") or "")
        ltv = re.search(r"(\d{2})% loan-to-value", desc)
        fico = re.search(r"(\d{3}) FICO", desc)
        assumptions = ", ".join(
            p
            for p in (f"Credit {fico.group(1)}" if fico else "", f"{ltv.group(1)} % LTV" if ltv else "")
            if p
        )
        out.append(
            Quote(
                "pennymac",
                name,
                kind,
                term,
                rate,
                m._num(item.get("annualPercentageRate"), 0, 30),
                points,
                valid,
                BY_KEY["pennymac"].url,
                assumptions,
            )
        )
    if not out:
        raise QuoteError("The Pennymac page has no rate row.")
    return out


def parse_afcu(page: str, *, today: date) -> list[Quote]:
    """America First: the first two desktop tables after the anchor mortgage-loan-rates."""
    start = page.find('id="mortgage-loan-rates"')
    if start < 0:
        raise QuoteError("The America First page has no mortgage rates.")
    out: list[Quote] = []
    pos = start
    for _ in range(2):
        t0 = page.find('<div class="cmp-table__desktop">', pos)
        if t0 < 0:
            break
        t1 = page.find("</table>", t0)
        pos = t1
        for row in re.findall(r"<tr>(.*?)</tr>", page[t0:t1], re.S):
            cells = [_plain(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
            if len(cells) < 4:
                continue
            kind, term = product_kind(cells[0])
            rate = _pct(cells[1])
            if kind is None or rate is None:
                continue
            if term is None and kind in ("fha", "va"):
                term = 30
            out.append(
                Quote(
                    "afcu",
                    cells[0],
                    kind,
                    term,
                    rate,
                    _pct(cells[3]),
                    _pct(cells[2]),
                    today.isoformat(),
                    BY_KEY["afcu"].url,
                    "Top credit",
                )
            )
    if not out:
        raise QuoteError("The America First page has no rate row.")
    return out


# ---------------------------------------------------------------- FRED (Optimal Blue)


_FICO_PART = {760: "GE740", 740: "GE740", 720: "B720A739", 700: "B700A719", 680: "B680A699"}


def fred_series(loan_type: str, term_years: int, band: int | None, ltv_pct: float) -> str:
    """Return the Optimal Blue series id on FRED for our loan."""
    if loan_type == "fha":
        return "OBMMIFHA30YF"
    if loan_type == "va":
        return "OBMMIVA30YF"
    if loan_type == "jumbo":
        return "OBMMIJUMBO30YF"
    if term_years == 15:
        return "OBMMIC15YF"
    b = band or m.DEFAULT_FICO_BAND
    fico = _FICO_PART.get(min(max((b // 20) * 20, 680), 760)) if b >= 680 else "LT680"
    return f"OBMMIC30YFLV{'LE80' if ltv_pct <= 80 else 'GT80'}F{fico}"


def load_fred_key(env: Mapping[str, str] | None = None) -> str | None:
    e = os.environ if env is None else env
    key = (e.get(FRED_KEY_ENV) or "").strip()
    if not key and e.get(FRED_KEY_FILE_ENV):
        try:
            key = Path(e[FRED_KEY_FILE_ENV]).read_text(encoding="utf-8").strip()
        except OSError:
            key = ""
    return key if re.fullmatch(r"[a-z0-9]{32}", key) else None


def parse_fred(raw: bytes | str, series: str, loan_type: str, term_years: int) -> Quote:
    """Return the newest value of an Optimal Blue series. The row gets the loan type and term of our query."""
    try:
        data = json.loads(raw)
    except ValueError:
        raise QuoteError("The FRED answer is not JSON.") from None
    for obs in data.get("observations") or []:
        value = m._num(obs.get("value"), 0.001, 19.999)
        if value is not None:
            return Quote(
                "fred",
                f"Optimal Blue {series}",
                loan_type,
                term_years,
                round(value, 3),
                None,
                None,
                str(obs.get("date") or "")[:10],
                f"https://fred.stlouisfed.org/series/{series}",
                "Locked loans, our credit band and LTV",
            )
    raise QuoteError("The FRED series has no value.")


# ---------------------------------------------------------------- the household estimate


def best_row(
    quotes: Sequence[Mapping[str, Any]], loan_type: str, term_years: int
) -> Mapping[str, Any] | None:
    """Return the lowest-rate row of one source with our loan type and term, or None."""
    pick = [q for q in quotes if q.get("term_years") == term_years and q.get("loan_type") == loan_type]
    return min(pick, key=lambda q: float(q["rate_pct"])) if pick else None


def matched_median(
    quotes: Sequence[Mapping[str, Any]], loan_type: str, term_years: int
) -> tuple[float | None, list[Mapping[str, Any]]]:
    """Return the median of the best matching row of each source, and those rows."""
    by_source: dict[str, list[Mapping[str, Any]]] = {}
    for q in quotes:
        by_source.setdefault(str(q.get("source")), []).append(q)
    picked = [r for rows in by_source.values() if (r := best_row(rows, loan_type, term_years)) is not None]
    if not picked:
        return None, []
    return round(statistics.median(float(r["rate_pct"]) for r in picked), 3), picked


def parse_date(text: Any) -> date | None:
    if isinstance(text, date):
        return text
    try:
        return datetime.fromisoformat(str(text)[:10]).date()
    except ValueError:
        return None
