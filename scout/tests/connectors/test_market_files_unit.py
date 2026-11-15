"""Unit tests of the market file connectors and the compare service (work package CMP-01).

No test sends a network request. The CSV text below copies the header of the Realtor.com files
(read on 2026-11-14). The rows are test values.
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import date
from pathlib import Path

import pytest

from scout.connectors import market_files as mf
from scout.core import compare
from scout.egress.deny import is_egress_denied_host
from scout.ingest.connector import RawItem, RejectRecord
from scout.ingest.sinks import get_sink
from scout.jobs.kinds import get_schedule_kind

SCOUT_DIR = Path(__file__).resolve().parents[2]
MIGRATION = SCOUT_DIR / "db" / "migrations" / "1030_cmp_01_market.sql"
SEED = SCOUT_DIR / "db" / "seeds" / "compare_reference.sql"

REALTOR_COUNTY_HEADER = (
    "month_date_yyyymm,county_fips,county_name,median_listing_price,median_listing_price_mm,"
    "median_listing_price_yy,active_listing_count,active_listing_count_mm,active_listing_count_yy,"
    "median_days_on_market,median_days_on_market_mm,median_days_on_market_yy,new_listing_count,"
    "new_listing_count_mm,new_listing_count_yy,price_increased_count,price_increased_count_mm,"
    "price_increased_count_yy,price_increased_share,price_increased_share_mm,price_increased_share_yy,"
    "price_reduced_count,price_reduced_count_mm,price_reduced_count_yy,price_reduced_share,"
    "price_reduced_share_mm,price_reduced_share_yy,pending_listing_count,pending_listing_count_mm,"
    "pending_listing_count_yy,median_listing_price_per_square_foot,median_listing_price_per_square_foot_mm,"
    "median_listing_price_per_square_foot_yy,median_square_feet,median_square_feet_mm,median_square_feet_yy,"
    "average_listing_price,average_listing_price_mm,average_listing_price_yy,total_listing_count,"
    "total_listing_count_mm,total_listing_count_yy,pending_ratio,pending_ratio_mm,pending_ratio_yy,quality_flag"
)


def realtor_row(
    month: str, fips: str, name: str, price: str, active: str, dom: str, new: str, share: str
) -> str:
    cells = [month, fips, f'"{name}"', price, "0.01", "0.02", active, "0.1", "0.1", dom, "0", "0", new]
    cells += ["0", "0", "0", "", "", "0.0", "0", "0", "10", "0", "0", share, "0", "0", "50", "0", "0"]
    cells += [
        "301.0",
        "0",
        "0",
        "1900.0",
        "0",
        "0",
        "600000.0",
        "0",
        "0",
        "900",
        "0",
        "0",
        "0.3",
        "0",
        "0",
        "0",
    ]
    return ",".join(cells)


COUNTY_CSV = "\n".join(
    [
        REALTOR_COUNTY_HEADER,
        realtor_row("202610", "16001", "ada, id", "559800.0", "2100", "45.0", "700", "0.2396"),
        realtor_row("202610", "49035", "salt lake, ut", "599900.0", "3300", "52.0", "900", "0.31"),
        realtor_row("202610", "40145", "wagoner, ok", "309695.0", "392", "74.0", "108", "0.2"),
        realtor_row("202609", "16001", "ada, id", "565000.0", "2050", "40.0", "", "NA"),
        realtor_row("bad", "16001", "ada, id", "1", "1", "1", "1", "0.1"),
        '"Note: a footnote line with, more, fields, than, the, header",' + ",".join(["x"] * 60),
        "",
    ]
)


# -- Realtor.com -------------------------------------------------------------------------------------


def test_realtor_rows_keep_only_mapped_regions() -> None:
    wanted = {k: v for k, v in mf.load_area_map()["realtor-research"].items() if k[0] == "county"}
    items = mf.realtor_rows(COUNTY_CSV, "county", wanted, source_url=mf.REALTOR_BASE + "x.csv")
    ids = sorted(i.external_id for i in items)
    assert ids == ["county:16001:202609", "county:16001:202610", "county:49035:202610"]
    assert all(i.source_url and i.source_url.startswith(mf.REALTOR_BASE) for i in items)
    first = next(i for i in items if i.external_id == "county:16001:202610")
    assert first.payload["area_slug"] == "id-ada-county"
    assert "median_listing_price_mm" not in first.payload


def test_realtor_fips_gets_five_digits() -> None:
    text = REALTOR_COUNTY_HEADER + "\n" + realtor_row("202610", "6001", "x", "1", "1", "1", "1", "0.1")
    items = mf.realtor_rows(text, "county", {("county", "06001"): "ut-salt-lake-county"})
    assert [i.external_id for i in items] == ["county:06001:202610"]


def test_realtor_stat_values() -> None:
    wanted = {("county", "16001"): "id-ada-county"}
    items = {i.external_id: i for i in mf.realtor_rows(COUNTY_CSV, "county", wanted)}
    stat = mf.realtor_stat(items["county:16001:202610"].payload)
    assert stat["kind"] == "file_row" and stat["area_slug"] == "id-ada-county"
    assert (stat["period_kind"], stat["period_start"], stat["period_end"]) == (
        "month",
        "2026-10-01",
        "2026-10-31",
    )
    v = stat["values"]
    assert v["median_list_price"] == 559800 and v["active_listings"] == 2100 and v["new_listings"] == 700
    assert v["median_days_on_market"] == 45.0 and v["median_price_per_sqft"] == 301.0
    assert v["price_drops_share"] == pytest.approx(0.2396)
    assert set(v) <= set(compare.MARKET_KEYS)
    blank = mf.realtor_stat(items["county:16001:202609"].payload)["values"]
    assert blank["new_listings"] is None and blank["price_drops_share"] is None


def test_realtor_stat_rejects_bad_rows() -> None:
    with pytest.raises(RejectRecord):
        mf.realtor_stat({"month_date_yyyymm": "2026-10", "area_slug": "id-ada-county"})
    with pytest.raises(RejectRecord):
        mf.realtor_stat({"month_date_yyyymm": "202610", "area_slug": "Bad Slug"})
    stat = mf.realtor_stat(
        {"month_date_yyyymm": "202602", "area_slug": "id-ada-county", "price_reduced_share": "4"}
    )
    assert stat["period_end"] == "2026-02-28" and stat["values"]["price_drops_share"] is None


def test_number_parsing() -> None:
    assert mf.number("1,234.5") == 1234.5
    assert mf.number("$12") == 12.0 and mf.number("98.5%") == 98.5
    for empty in (None, "", "NA", "nan", "abc", "inf"):
        assert mf.number(empty) is None
    assert mf.whole("559800.4") == 559800
    assert mf.month_period("202612") == (date(2026, 12, 1), date(2026, 12, 31))
    with pytest.raises(ValueError):
        mf.month_period("20261")


def test_realtor_plan_permits_only_known_files() -> None:
    c = mf.RealtorFilesConnector()
    assert c.plan(None, {}) == ["county"]
    assert c.plan(None, {"files": ["county", "zip", "county"]}) == ["county", "zip"]
    assert c.plan(None, {"files": "county_history"}) == ["county_history"]
    for bad in (["zip_history"], ["../x"], [], "metro"):
        with pytest.raises(mf.MarketFileError):
            c.plan(None, {"files": bad})


def test_realtor_normalize_gives_market_stat_candidate() -> None:
    wanted = {("county", "49035"): "ut-salt-lake-county"}
    item = mf.realtor_rows(COUNTY_CSV, "county", wanted)[0]
    (cand,) = mf.RealtorFilesConnector().normalize(item)
    assert cand.entity_type == "market_stat" and cand.data["area_slug"] == "ut-salt-lake-county"
    with pytest.raises(RejectRecord):
        mf.RealtorFilesConnector().normalize(RawItem(external_id="x", payload_text="a,b"))


# -- deny list and URL checks ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://files.zillowstatic.com/research/public_csvs/zhvi/Zip_zhvi.csv",
        "https://www.zillow.com/research/data/",
        "https://www.redfin.com/news/data-center/",
        "https://www.realtor.com/research/data/",
        "https://example.org/Reports/Core/x.csv",
        mf.REALTOR_BASE + "RDC_Inventory_Core_Metrics_County.csv?x=1",
        "http://" + mf.REALTOR_HOST + "/Reports/Core/RDC_Inventory_Core_Metrics_County.csv",
    ],
)
def test_check_file_url_refuses(url: str) -> None:
    with pytest.raises(mf.MarketFileError):
        mf.check_file_url(url)


def test_permitted_files_are_not_portal_hosts() -> None:
    for spec in mf.REALTOR_FILES.values():
        mf.check_file_url(mf.REALTOR_BASE + spec.path)
    for spec in mf.REDFIN_FILES.values():
        mf.check_file_url(mf.REDFIN_BASE + spec.path)
    assert not is_egress_denied_host(mf.REALTOR_HOST)
    assert not is_egress_denied_host(mf.REDFIN_HOST)
    assert is_egress_denied_host("files.zillowstatic.com")


def test_no_zillow_file_anywhere() -> None:
    """No Zillow file is fetched (acceptance check): no Zillow URL in the code, the migration or the map."""
    source = Path(mf.__file__).read_text(encoding="utf-8")
    assert not re.search(r"https?://[^\s\"']*zillow", source, re.I)
    sql_lines = [
        ln for ln in MIGRATION.read_text(encoding="utf-8").splitlines() if not ln.lstrip().startswith("--")
    ]
    assert "zillow" not in "\n".join(sql_lines).lower()
    assert all("zillow" not in s for s in mf.load_area_map())
    assert "zillow" not in mf.AREA_MAP_FILE.read_text(encoding="utf-8").lower()


# -- Redfin Data Center ------------------------------------------------------------------------------

REDFIN_CSV = (
    "PERIOD BEGIN,PERIOD END,REGION ID,REGION TYPE,REGION NAME,METRO,MEDIAN SALE PRICE NSA ($),"
    "MEDIAN SALE PRICE PER SQ.FT. ($),HOMES SOLD,NEW LISTINGS,INVENTORY,MEDIAN DAYS ON MARKET (DAYS),"
    "MONTHS OF SUPPLY,AVERAGE SALE TO LIST RATIO (%)\n"
    '2026-08-01,2026-10-31,503904,neighborhood,Southeast Boise,"Boise City, ID metro area",549737,334.33,138,'
    "60,25,17,NA,99.1\n"
    '2026-08-01,2026-10-31,999999,neighborhood,Somewhere,"X, ID metro area",1,1,1,1,1,1,1,1\n'
    '2026-07-01,2026-09-30,503904,neighborhood,Southeast Boise,"Boise City, ID metro'
)


def test_redfin_rows_drop_cut_line_and_map_regions() -> None:
    wanted = {k: v for k, v in mf.load_area_map()["redfin-data-center"].items() if k[0] == "neighborhood"}
    items = mf.redfin_rows(REDFIN_CSV, "neighborhood", wanted, partial=True)
    assert [i.external_id for i in items] == ["neighborhood:503904:2026-08-01:2026-10-31"]
    stat = mf.redfin_stat(items[0].payload)
    assert stat["area_slug"] == "id-boise-southeast" and stat["period_kind"] == "quarter"
    v = stat["values"]
    assert v["median_sale_price"] == 549737 and v["median_price_per_sqft"] == 334.33
    assert v["homes_sold"] == 138 and v["active_listings"] == 25 and v["months_of_supply"] is None
    assert v["sale_to_list_ratio"] == pytest.approx(0.991)


def test_redfin_city_rows_match_by_name() -> None:
    text = "PERIOD BEGIN,PERIOD END,REGION ID,REGION TYPE,REGION NAME,HOMES SOLD\n"
    text += "2026-10-01,2026-10-31,17,place,Lehi UT,1\n"
    text += '2026-10-01,2026-10-31,18,place,"Lehi, UT",237\n'
    wanted = {k: v for k, v in mf.load_area_map()["redfin-data-center"].items() if k[0] == "city"}
    items = mf.redfin_rows(text, "city", wanted, partial=False)
    assert len(items) == 1 and items[0].payload["area_slug"] == "ut-lehi"
    assert mf.redfin_stat(items[0].payload)["period_kind"] == "month"


def test_redfin_plan() -> None:
    assert mf.RedfinDataCenterConnector().plan(None, {}) == ["neighborhood", "city"]
    assert mf.RedfinDataCenterConnector.provider_key == "redfin-data-center"


# -- area map ----------------------------------------------------------------------------------------


def test_area_map_slugs_exist_in_area_seed() -> None:
    slugs: set[str] = set()
    for path in (SCOUT_DIR / "data" / "areas").glob("*.geojson"):
        for feature in json.loads(path.read_text(encoding="utf-8"))["features"]:
            slugs.add(feature["properties"]["slug"])
    mapping = mf.load_area_map()
    assert set(mapping) == {"realtor-research", "redfin-data-center"}
    for source in mapping.values():
        for slug in source.values():
            assert slug in slugs, slug
    assert mapping["realtor-research"][("county", "16001")] == "id-ada-county"
    assert mapping["realtor-research"][("county", "49035")] == "ut-salt-lake-county"


def test_default_compare_areas_exist() -> None:
    slugs: set[str] = set()
    for path in (SCOUT_DIR / "data" / "areas").glob("*.geojson"):
        slugs |= {f["properties"]["slug"] for f in json.loads(path.read_text(encoding="utf-8"))["features"]}
    assert set(compare.DEFAULT_AREA_SLUGS) <= slugs


# -- app statistics connector ------------------------------------------------------------------------


def test_month_periods() -> None:
    assert mf.month_periods(date(2026, 11, 14), 3) == [
        (date(2026, 9, 1), date(2026, 9, 30)),
        (date(2026, 10, 1), date(2026, 10, 31)),
        (date(2026, 11, 1), date(2026, 11, 14)),
    ]
    with pytest.raises(mf.MarketFileError):
        mf.month_periods(date(2026, 11, 14), 0)


def test_app_stats_connector_sends_no_request() -> None:
    c = mf.AppStatsConnector()
    assert c.provider_key is None
    plan = c.plan(None, {"months": 2, "today": "2026-11-14"})
    assert plan == [(date(2026, 10, 1), date(2026, 10, 31)), (date(2026, 11, 1), date(2026, 11, 14))]

    class NoHttp:
        async def request(self, *a: object, **k: object) -> None:
            raise AssertionError("The app statistics must send no request.")

    class Ctx:
        http = NoHttp()

    items = list(asyncio.run(c.fetch(Ctx(), plan[0])))  # type: ignore[arg-type]
    assert [i.external_id for i in items] == ["app-stats:month:2026-10-01"]
    (cand,) = c.normalize(items[0])
    assert cand.data == {
        "kind": "app_stats",
        "period_kind": "month",
        "period_start": "2026-10-01",
        "period_end": "2026-10-31",
    }
    with pytest.raises(mf.MarketFileError):
        c.plan(None, {"months": "2"})


def test_registrations() -> None:
    assert get_sink("market_stat") is mf.SINK
    for kind, connector in (
        ("market.realtor_files", "realtor-research-files"),
        ("market.redfin_files", "redfin-data-center"),
        ("market.app_stats", "scout-app-stats"),
    ):
        entry = get_schedule_kind(kind)
        assert entry is not None and entry.connector == connector
    from scout.jobs.runtime import CONNECTOR_MODULES

    assert "scout.connectors.market_files" in CONNECTOR_MODULES


# -- migration and seed ------------------------------------------------------------------------------


def test_migration_defines_each_measure_and_keeps_providers_off() -> None:
    text = MIGRATION.read_text(encoding="utf-8")
    up = text.split("-- migrate:down")[0]
    for key in compare.MARKET_KEYS + compare.LISTING_METRIC_KEYS:
        assert f"('{key}'," in up, key
    seed_keys = set(re.findall(r"'((?:climate|aqi)_[a-z0-9_]+)'", SEED.read_text(encoding="utf-8")))
    assert seed_keys and all(f"'{k}'," in up for k in seed_keys)
    provider_columns = re.findall(r"INSERT INTO jobs\.provider \(([^)]*)\)", up)
    assert len(provider_columns) == 2 and all("enabled" not in c for c in provider_columns)
    assert "'Disabled until Redfin answers" in up
    assert "redfin-public-data.s3.us-west-2.amazonaws.com" in up
    # Only the app statistics schedule is enabled. It sends no request.
    schedules = re.findall(r"VALUES \('(market\.[a-z_]+)'.*?interval '[^']+', (true|false)", up)
    assert dict(schedules) == {
        "market.realtor_files": "false",
        "market.redfin_files": "false",
        "market.app_stats": "true",
    }


# -- compare helpers ---------------------------------------------------------------------------------


def test_period_labels() -> None:
    assert compare.period_label("month", date(2026, 10, 1), date(2026, 10, 31)) == "October 2026"
    assert (
        compare.period_label("month", date(2026, 11, 1), date(2026, 11, 14)) == "November 2026 to 2026-11-14"
    )
    assert compare.period_label("year", date(2025, 1, 1), date(2025, 12, 31)) == "2025"
    assert compare.period_label("year", date(1991, 1, 1), date(2020, 12, 31)) == "1991 to 2020"
    assert compare.period_label("quarter", date(2026, 8, 1), date(2026, 10, 31)) == "2026-08-01 to 2026-10-31"


def test_parse_slugs_and_groups() -> None:
    assert compare.parse_slugs("a, b,,a") == ["a", "b"]
    assert compare.parse_slugs(None) == []
    with pytest.raises(compare.CompareError):
        compare.parse_slugs("a,b,c,d,e")
    assert compare.metric_group("climate_annual_snowfall_in") == "climate"
    assert compare.metric_group("aqi_good_days") == "air"
    assert compare.metric_group("acs_median_real_estate_tax") == "cost"
    assert compare.metric_group("acs_population") == "people"
    assert compare.metric_group("nri_risk_score") == "hazards"
    assert compare.listing_metric_key("avg_dom") == "listing_avg_dom"
    assert compare.listing_metric_key("listing_new") == "listing_new"
    assert compare.listing_metric_key("median_list_price") is None
    assert [g for g, _ in compare.GROUPS][:5] == ["market", "cost", "climate", "air", "hazards"]


def test_source_labels_do_not_mix_definitions() -> None:
    m = {x.key: x for x in compare.MARKET_MEASURES}
    assert "sale" in m["median_price_per_sqft"].label_for("redfin-data-center")
    assert "list" in m["median_price_per_sqft"].label_for("realtor-research")
    assert m["median_days_on_market"].label_for("redfin-data-center") != m["median_days_on_market"].label_for(
        "realtor-research"
    )


def test_mcp_tools_are_read_only() -> None:
    from scout.mcp import server

    tools = {t.name: t for t in asyncio.run(server.build_server().list_tools())}
    for name in ("compare_areas", "get_market_trend"):
        ann = tools[name].annotations
        wire = ann.model_dump(by_alias=True, exclude_none=True) if ann is not None else {}
        assert wire.get("readOnlyHint") is True and wire.get("openWorldHint") is False
        assert wire.get("destructiveHint") is False
