"""Tests of the city link seed and the AI-13 migration (subsystem-area-intel.md section 11, row AI-13).

These tests need no database and no network. The database checks are in scout/db/tests/ai_13_checks.sql.
scout/ops/ci/migrations.sh runs them after it loads the seeds.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from scout.core import city_links_seed
from scout.core.city_links_seed import CityLinkSeedError, build_sql, load

PROJECT_DIR = Path(__file__).resolve().parents[2]
MIGRATION = PROJECT_DIR / "db" / "migrations" / "0340_ai_13_rule_area_assign.sql"
LINKS = load()
BY_KEY = {(x.area, x.kind): x for x in LINKS}

# Cities with no usable permit source (subsystem-area-intel.md section 12, item 2).
# "Unincorporated Salt Lake County and the metro townships" maps to the county and the township areas.
ITEM_2_AREAS = {
    "ut-west-valley-city", "ut-west-jordan", "ut-sandy", "ut-south-jordan", "ut-draper", "ut-riverton",
    "ut-murray", "ut-taylorsville", "ut-herriman", "ut-millcreek", "ut-cottonwood-heights", "ut-holladay",
    "ut-midvale", "ut-south-salt-lake", "ut-bluffdale", "ut-salt-lake-county", "ut-magna", "ut-kearns",
    "ut-white-city", "ut-emigration-canyon", "ut-copperton", "ut-lehi", "id-meridian", "id-eagle",
    "id-star", "id-kuna", "id-garden-city", "id-ada-county",
}  # fmt: skip


def test_each_item_2_city_has_a_permit_portal_link() -> None:
    missing = sorted(a for a in ITEM_2_AREAS if (a, "permit_portal") not in BY_KEY)
    assert missing == []
    for area in ITEM_2_AREAS:
        assert BY_KEY[(area, "permit_portal")].url.startswith("https://")


def test_all_permit_portal_rows_of_pc_6a_load() -> None:
    portals = [x for x in LINKS if x.kind == "permit_portal"]
    assert len(portals) == 32
    assert ("ut-salt-lake-city", "permit_portal") in BY_KEY
    assert ("id-boise", "permit_portal") in BY_KEY


def test_permit_portal_rows_are_not_verified() -> None:
    # Design row AI-13: each permit_portal row has verified = false.
    # The PC-6a flag means "an official page linked to the portal". That is weaker than the column
    # meaning "a person or a research task opened the page and confirmed it".
    for x in LINKS:
        if x.kind == "permit_portal":
            assert not x.verified and x.verified_on is None
            assert x.source_url is None or x.source_url.startswith("https://")
    slc = BY_KEY[("ut-salt-lake-city", "permit_portal")]
    assert slc.source_url == "https://www.slc.gov/buildingservices/how-to-research-building-permits-online/"
    assert slc.public_search == "yes"
    assert slc.search_url and slc.search_url.startswith("https://aca-prod.accela.com/")


def test_no_seed_link_is_verified() -> None:
    assert LINKS
    for x in LINKS:
        assert not x.verified and x.verified_on is None
    sql = city_links_seed.build_sql(LINKS)
    assert "DATE '" not in sql
    # A column of NULL values only has the type text in VALUES. The seed must cast it.
    assert "v.verified_on::date" in sql


def test_permit_report_rows_come_from_the_issued_report_column() -> None:
    reports = {x.area for x in LINKS if x.kind == "permit_report"}
    assert {"ut-salt-lake-city", "id-boise", "ut-riverton", "ut-herriman", "id-ada-county"} <= reports
    assert "ut-sandy" not in reports
    assert BY_KEY[("ut-riverton", "permit_report")].note == "Lists of issued permits. Format: pdf, xlsx."


def test_yaml_links() -> None:
    assert BY_KEY[("ut-salt-lake-county", "recorder_search")].url.startswith(
        "https://www.saltlakecounty.gov/"
    )
    assert BY_KEY[("ut-lehi", "recorder_search")].url == "https://recorder.utahcounty.gov/find-records"
    assert ("id-ada-county", "recorder_search") in BY_KEY
    assert ("ut-salt-lake-city", "agendas") in BY_KEY


def test_no_portal_host_in_any_link() -> None:
    portal = re.compile(r"(redfin|zillow|realtor|homes|trulia|rdcpix|zillowstatic)\.(com|net)", re.I)
    for x in LINKS:
        for url in (x.url, x.search_url, x.source_url):
            assert url is None or not portal.search(url), url


def test_seed_file_is_up_to_date() -> None:
    assert city_links_seed.main(["--check"]) == 0


def test_build_sql_is_stable_and_complete() -> None:
    text = build_sql(LINKS)
    assert text == build_sql(list(LINKS))
    assert [(x.area, x.kind) for x in LINKS] == sorted((x.area, x.kind) for x in LINKS)
    assert text.count("\n  ('") == len(LINKS)
    assert "ON CONFLICT (area_id, kind) DO UPDATE" in text
    assert "DELETE" not in text
    assert text.startswith("-- City link seed") and text.rstrip().endswith("COMMIT;")


def test_sql_literal_escapes_quotes() -> None:
    assert city_links_seed._lit("Apply 'now'") == "'Apply ''now'''"
    with pytest.raises(CityLinkSeedError):
        city_links_seed._lit("a\x00b")


def _yaml(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "city_links.yaml"
    path.write_text("links:\n" + body, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("  - {area: ut-lehi, kind: permit_portal, url: 'https://example.org/'}\n", "permit_portals.csv"),
        ("  - {area: ut-lehi, kind: blog, url: 'https://example.org/'}\n", "kind must be one of"),
        ("  - {area: ut-lehi, kind: agendas, url: 'http://example.org/'}\n", "https URL"),
        ("  - {area: ut-lehi, kind: agendas, url: 'https://example.org/a b'}\n", "https URL"),
        ("  - {area: ut-lehi, kind: agendas, url: 'https://example.org/', verified: true}\n", "verified_on"),
        (
            "  - {area: ut-lehi, kind: agendas, url: 'https://example.org/', verified: 'yes'}\n",
            "true or false",
        ),
        ("  - {area: ut-lehi, kind: agendas, url: 'https://example.org/', colour: red}\n", "unknown keys"),
        (
            "  - {area: ut-nowhere, kind: agendas, url: 'https://example.org/'}\n",
            "is not in scout/data/areas",
        ),
        (
            "  - {area: ut-lehi, kind: agendas, url: 'https://example.org/'}\n"
            "  - {area: ut-lehi, kind: agendas, url: 'https://example.org/b'}\n",
            "second agendas link",
        ),
        (
            "  - {area: ut-lehi, kind: agendas, url: 'https://example.org/', note: '" + "x" * 2001 + "'}\n",
            "2000",
        ),
    ],
)
def test_bad_yaml_is_refused(tmp_path: Path, body: str, message: str) -> None:
    with pytest.raises(CityLinkSeedError, match=re.escape(message)):
        load(yaml_path=_yaml(tmp_path, body))


def test_bad_csv_is_refused(tmp_path: Path) -> None:
    src = city_links_seed.PERMIT_PORTALS_FILE
    bad = tmp_path / "permit_portals.csv"
    shutil.copy(src, bad)
    text = bad.read_text(encoding="utf-8").replace(",ut-lehi,", ",ut-nowhere,", 1)
    bad.write_text(text, encoding="utf-8")
    with pytest.raises(CityLinkSeedError, match="ut-nowhere"):
        load(csv_path=bad)


def test_main_reports_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = _yaml(tmp_path, "  - {area: ut-lehi, kind: blog, url: 'https://example.org/'}\n")
    assert city_links_seed.main(["--yaml", str(path), "--out", str(tmp_path / "x.sql")]) == 2
    assert "city_links_seed:" in capsys.readouterr().err


# Static checks of the migration ---------------------------------------------------------------------------


def _up() -> str:
    return MIGRATION.read_text(encoding="utf-8").split("-- migrate:down", 1)[0]


def test_migration_uses_only_rule_area_rows() -> None:
    up = _up()
    # The lookup reads only the parts table. Only active rule areas get parts.
    body = up.split("CREATE FUNCTION core.place_rule_area(", 1)[1].split("$fn$;", 1)[0]
    assert body.count("FROM core.rule_area_part r") == 2
    assert "core.area" not in body
    assert "ST_Covers(r.geom, p_geom::geometry)" in body
    refresh = up.split("CREATE FUNCTION core.rule_area_part_refresh", 1)[1].split("$fn$;", 1)[0]
    assert "WHERE a.id = p_area_id AND a.is_rule_area AND a.hidden_at IS NULL" in refresh


def test_migration_triggers_and_role_reset() -> None:
    up = _up()
    assert (
        "CREATE TRIGGER place_set_rule_area BEFORE INSERT OR UPDATE OF geom, rule_area_id ON core.place" in up
    )
    assert "AFTER INSERT ON core.area" in up
    assert "AFTER UPDATE OF geom, is_rule_area, hidden_at ON core.area" in up
    assert "SECURITY DEFINER" in up
    # AI-13 owns one table: the lookup parts.
    assert re.findall(r"CREATE TABLE (\S+)", up) == ["core.rule_area_part"]
    # dbmate writes schema_migrations after the file. The file must give back the role first.
    assert up.rstrip().endswith("RESET ROLE;")
    down = MIGRATION.read_text(encoding="utf-8").split("-- migrate:down", 1)[1]
    assert "DROP TRIGGER IF EXISTS place_set_rule_area ON core.place;" in down
    assert down.rstrip().endswith("RESET ROLE;")


def test_migration_comments_have_no_semicolon() -> None:
    # Simplified Technical English rule of CLAUDE.md section 9.
    for line in MIGRATION.read_text(encoding="utf-8").splitlines():
        if line.lstrip().startswith("--"):
            assert ";" not in line, line
