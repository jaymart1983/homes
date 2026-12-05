"""Database tests of the search part seed (work package L1c, review finding 2).

The seed scout/db/seeds/search_parts.sql must keep each switch when the plan is the same. A new plan
must set each switch from the plan and turn off each old polygon part. At the end, the seed checks
the cover and the overlap of the enabled polygon parts. A failed check rolls back the seed.

The tests run only when SCOUT_TEST_PG_URL is set (see tests/jobs/conftest.py).
scout/ops/ci/egress.sh starts the test server. No test sends a request to the network.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest

from scout.connectors import search_parts as sp

SEEDS = Path(__file__).resolve().parents[2] / "db" / "seeds"
PROVIDER = sp.PROVIDER_KEY
SLCO = "ut-salt-lake-county"
CLEAN_SQL = "DELETE FROM jobs.search_part WHERE provider_key = %s"


def _load_seed(dsn: str) -> None:
    """Load the search part seed on a new connection. A failed seed leaves no open transaction."""
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute((SEEDS / "search_parts.sql").read_text(encoding="utf-8"))  # type: ignore[arg-type]


def _parts(conn: psycopg.Connection) -> dict[str, dict[str, Any]]:
    rows = conn.execute(
        "SELECT label, kind, enabled, query, test_rows FROM jobs.search_part WHERE provider_key = %s",
        (PROVIDER,),
    ).fetchall()
    return {r[0]: {"kind": r[1], "enabled": r[2], "query": r[3], "test_rows": r[4]} for r in rows}


def _copy_part(conn: psycopg.Connection, source: str, label: str, enabled: bool = True) -> None:
    """Insert a polygon part with the area and the query of another part."""
    conn.execute(
        """
        INSERT INTO jobs.search_part (provider_key, label, area_id, kind, query, enabled)
        SELECT provider_key, %s, area_id, kind, query, %s FROM jobs.search_part
         WHERE provider_key = %s AND label = %s
        """,
        (label, enabled, PROVIDER, source),
    )


def _set(conn: psycopg.Connection, label: str, column: str, value: Any) -> None:
    assert column in ("enabled", "test_rows")
    conn.execute(
        f"UPDATE jobs.search_part SET {column} = %s WHERE provider_key = %s AND label = %s",  # noqa: S608
        (value, PROVIDER, label),
    )


@pytest.fixture
def seeded(db: dict[str, str]) -> Iterator[psycopg.Connection]:
    """Load the area seed, remove each part of the provider and load the search part seed one time."""
    dsn = db["dsn"]
    with psycopg.connect(dsn, autocommit=True) as conn:
        row = conn.execute("SELECT count(*) FROM core.area WHERE collect").fetchone()
        if row is None or row[0] < 2:
            conn.execute((SEEDS / "areas.sql").read_text(encoding="utf-8"))  # type: ignore[arg-type]
        conn.execute(CLEAN_SQL, (PROVIDER,))
        _load_seed(dsn)
        try:
            yield conn
        finally:
            conn.execute(CLEAN_SQL, (PROVIDER,))


def test_first_load_follows_the_plan(seeded: psycopg.Connection) -> None:
    parts = _parts(seeded)
    plan = {p.label: p for p in sp.load_plan().parts}
    assert set(parts) == set(plan)
    for label, part in plan.items():
        assert parts[label]["enabled"] is part.enabled, label
        assert parts[label]["test_rows"] == part.test_rows, label


def test_same_plan_keeps_each_switch(seeded: psycopg.Connection, db: dict[str, str]) -> None:
    # A split by the job: the parent is off and a child with the same polygon is on.
    _set(seeded, f"{SLCO}-t01", "enabled", False)
    _copy_part(seeded, f"{SLCO}-t01", f"{SLCO}-t01-a")
    before = _parts(seeded)
    _load_seed(db["dsn"])
    assert _parts(seeded) == before


def test_location_mode_passes_the_check(seeded: psycopg.Connection, db: dict[str, str]) -> None:
    # The emergency option of the runbook, step 3: only the location parts are on.
    seeded.execute(
        "UPDATE jobs.search_part SET enabled = (kind = 'location') WHERE provider_key = %s", (PROVIDER,)
    )
    before = _parts(seeded)
    _load_seed(db["dsn"])
    assert _parts(seeded) == before


def test_new_plan_resets_switches_and_turns_off_old_tiles(
    seeded: psycopg.Connection, db: dict[str, str]
) -> None:
    # A changed query makes the plan new. Old split children and old labels must go off.
    seeded.execute(
        """
        UPDATE jobs.search_part t SET query = s.query
          FROM jobs.search_part s
         WHERE t.provider_key = %(p)s AND s.provider_key = %(p)s
           AND t.label = %(t)s AND s.label = %(s)s
        """,
        {"p": PROVIDER, "t": f"{SLCO}-t02", "s": f"{SLCO}-t01"},
    )
    _set(seeded, f"{SLCO}-t03", "enabled", False)
    _copy_part(seeded, f"{SLCO}-t03", f"{SLCO}-t03-a")
    _copy_part(seeded, f"{SLCO}-t04", f"{SLCO}-t99")
    _set(seeded, f"{SLCO}-location", "enabled", True)
    _load_seed(db["dsn"])
    parts = _parts(seeded)
    plan = {p.label: p for p in sp.load_plan().parts}
    for label, part in plan.items():
        assert parts[label]["enabled"] is part.enabled, label
    assert parts[f"{SLCO}-t02"]["query"] != parts[f"{SLCO}-t01"]["query"]
    assert parts[f"{SLCO}-t03-a"]["enabled"] is False
    assert parts[f"{SLCO}-t99"]["enabled"] is False


def test_a_gap_stops_the_seed_and_changes_nothing(seeded: psycopg.Connection, db: dict[str, str]) -> None:
    # A plan part that stays off with no child leaves a gap.
    _set(seeded, f"{SLCO}-t05", "enabled", False)
    _set(seeded, f"{SLCO}-t01", "test_rows", 1)
    with pytest.raises(psycopg.errors.RaiseException, match=f"parts of {SLCO} do not cover the area"):
        _load_seed(db["dsn"])
    parts = _parts(seeded)
    assert parts[f"{SLCO}-t01"]["test_rows"] == 1
    assert parts[f"{SLCO}-t05"]["enabled"] is False


def test_an_overlap_stops_the_seed(seeded: psycopg.Connection, db: dict[str, str]) -> None:
    # An old part that is on and is not in the plan overlaps a plan part. The plan is the same.
    _copy_part(seeded, "ut-lehi-t01", "ut-lehi-t01-old")
    with pytest.raises(psycopg.errors.RaiseException, match="parts of ut-lehi overlap by"):
        _load_seed(db["dsn"])
