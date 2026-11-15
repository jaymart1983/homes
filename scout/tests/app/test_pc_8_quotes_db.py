"""PC-8 tests against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

The module makes its own database with all migrations and the PC-1 seed.

Covered checks (subsystem-property-context.md section 10, row PC-8, and sections 6.4 and 6.5):
- The quote entry form of the explorer stores a quote as one change set with an audit row.
- With 3 quotes with different dwelling limits, the stored k_area equals the median of the ratios of
  section 6.4 step 6. The model values come from scout.records.insurance (PC-7).
- An area with fewer than 3 HO-3 quotes has no factor. A hidden quote and a flood quote do not count.
- The stored rule of section 6.5 is the rule of the pure functions.
- The estimate of PC-7 applies the stored factor.
- Each route needs a session. Each change needs the CSRF token. No route sends a request.
- Review fixes: a calculation takes the calibration lock before it reads the quotes. A failed calculation
  does not fail the save of a quote. The form refuses a duplicate quote.

Each quote value is a test value.
"""

from __future__ import annotations

import asyncio
import dataclasses
import secrets
from collections.abc import Iterator
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from statistics import median
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from scout.api.app import create_app
from scout.api.config import Settings, load_settings
from scout.records import calibrate as cal
from scout.records import insurance as ins
from tests.app.conftest import ORIGIN, ROLE_PASSWORD, apply_migrations, make_env
from tests.app.test_aud01_db import Person, _person, _skip_without_db

SEED = Path(__file__).resolve().parents[2] / "db" / "seeds" / "property_context.sql"
BASE = "/api/explorer/insurance-quotes"

SEED_SQL = """
INSERT INTO core.source (slug, name, kind) VALUES ('pc-8-test', 'PC-8 test listings', 'api');
-- Listings 1 to 4: Salt Lake County. Listing 5: Ada County. Listing 6: a lot (no HO-3 value).
INSERT INTO core.listing (address_line, city, state, postal_code, county, address_key, geom, status,
                          list_price, beds, baths, sqft, year_built, property_type, source_id,
                          created_by, updated_by)
SELECT g || ' Quote St', CASE WHEN g = 5 THEN 'Boise' ELSE 'Murray' END,
       CASE WHEN g = 5 THEN 'ID' ELSE 'UT' END, '84107',
       CASE WHEN g = 5 THEN 'Ada' ELSE 'Salt Lake' END, g || ' quote st',
       ST_SetSRID(ST_MakePoint(-111.89 + g * 0.0001, 40.66), 4326)::geography,
       'active', 500000 + g * 10000, 3, 2.0,
       CASE WHEN g = 6 THEN NULL ELSE 1600 + g * 200 END, 1990 + g,
       CASE WHEN g = 6 THEN 'land' ELSE 'single_family' END,
       (SELECT id FROM core.source WHERE slug = 'pc-8-test'), 'connector:pc-8-test', 'connector:pc-8-test'
  FROM generate_series(1, 6) g;
-- Listings 1 and 2 have a stored Redfin estimate.
INSERT INTO core.listing_detail
       (listing_id, insurance_estimate, fetched_at, source_id, created_by, updated_by)
SELECT l.id, 1500, now(), l.source_id, 'connector:pc-8-test', 'connector:pc-8-test'
  FROM core.listing l WHERE l.address_key IN ('1 quote st', '2 quote st');
"""


@pytest.fixture(scope="module")
def pc8_db() -> Iterator[dict[str, Any]]:
    url = _skip_without_db()
    name = "pc8_" + secrets.token_hex(4)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    params = conninfo_to_dict(url)
    params["dbname"] = name
    dsn = make_conninfo(**params)
    try:
        apply_migrations(dsn)
        with psycopg.connect(dsn, autocommit=True) as conn:
            for role in ("scout_app", "scout_explorer", "scout_readonly"):
                conn.execute(
                    sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(ROLE_PASSWORD)
                    )
                )
            conn.execute(SEED.read_text(encoding="utf-8"))  # type: ignore[arg-type]
            conn.execute(SEED_SQL)  # type: ignore[arg-type]
            ids = dict(conn.execute("SELECT address_key, id FROM core.listing").fetchall())
        yield {
            "dsn": dsn,
            "host": params.get("host", "127.0.0.1"),
            "port": params.get("port", "5432"),
            "name": name,
            "listing": {n: int(ids[f"{n} quote st"]) for n in range(1, 7)},
        }
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture(scope="module")
def pc8_settings(pc8_db: dict) -> Settings:
    return load_settings(
        make_env(
            SCOUT_DB_HOST=pc8_db["host"], SCOUT_DB_PORT=str(pc8_db["port"]), SCOUT_DB_NAME=pc8_db["name"]
        )
    )


@pytest.fixture(scope="module")
def owner(pc8_settings: Settings, pc8_db: dict) -> Iterator[Person]:
    yield from _person(pc8_settings, pc8_db["dsn"], "admin")


@pytest.fixture(scope="module")
def wife(pc8_settings: Settings, pc8_db: dict) -> Iterator[Person]:
    yield from _person(pc8_settings, pc8_db["dsn"], "member")


@pytest.fixture
def su(pc8_db: dict) -> Iterator[psycopg.Connection]:
    with psycopg.connect(pc8_db["dsn"], autocommit=True) as conn:
        yield conn


@pytest.fixture
def clean(su: psycopg.Connection) -> None:
    """Start each test with no quote and no calibration."""
    su.execute("DELETE FROM core.insurance_estimate")
    su.execute("DELETE FROM core.insurance_quote")
    su.execute("DELETE FROM ops.setting WHERE key IN ('insurance.k_area', 'insurance.calibration')")


def _arun(dsn: str, fn: Any) -> Any:
    async def main() -> Any:
        async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
            return await fn(conn)

    return asyncio.run(main())


def model_rate(pc8_db: dict, n: int) -> Fraction:
    """Return model_mid / C of test listing n from the model of PC-7 with no calibration factor."""

    async def go(conn: psycopg.AsyncConnection) -> Fraction:
        model = await ins.load_model(conn)
        item = (await ins.read_inputs(conn, [pc8_db["listing"][n]]))[0]
        assert item.inputs is not None
        est = ins.estimate(dataclasses.replace(item.inputs, k_area=None), model)
        return Fraction(str(est.inputs["exact"]["mid"])) / Fraction(str(est.inputs["C"]))

    return _arun(pc8_db["dsn"], go)


def quote(pc8_db: dict, n: int, premium: str, limit: int | None, **kw: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "listing_id": pc8_db["listing"][n],
        "carrier": f"Test Carrier {n}",
        "quoted_on": "2026-11-10",
        "line": "ho3",
        "dwelling_limit": limit,
        "deductible": 1000,
        "liability_limit": 300000,
        "premium": premium,
    }
    body.update(kw)
    return {k: v for k, v in body.items() if v is not None}


def setting(su: psycopg.Connection, key: str) -> Any:
    row = su.execute("SELECT value FROM ops.setting WHERE key = %s", (key,)).fetchone()
    return row[0] if row else None


# Three quotes with different dwelling limits (listings 1, 2 and 3).
THREE = [(1, "1500.00", 500_000), (2, "1800.00", 450_000), (3, "1300.50", 400_000)]


def add_three(owner: Person, pc8_db: dict) -> list[dict[str, Any]]:
    out = []
    for n, premium, limit in THREE:
        r = owner.post(BASE, quote(pc8_db, n, premium, limit))
        assert r.status_code == 201, r.text
        out.append(r.json())
    return out


def expected_k(pc8_db: dict) -> Fraction:
    return median(Fraction(premium) / limit / model_rate(pc8_db, n) for n, premium, limit in THREE)


# ------------------------------------------------------------------------------------------ auth


def test_each_route_needs_a_session(pc8_settings: Settings, pc8_db: dict) -> None:
    with TestClient(create_app(pc8_settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        assert c.get(BASE).status_code == 401
        assert c.get(f"{BASE}/listing/1").status_code == 401
        assert c.post(BASE, json=quote(pc8_db, 1, "1500", 500_000)).status_code == 401
        assert c.post(f"{BASE}/recalculate").status_code == 401
        assert c.post(f"{BASE}/1/hide").status_code == 401
        assert c.post(f"{BASE}/1/unhide").status_code == 401


def test_a_change_needs_the_csrf_token(
    owner: Person, pc8_db: dict, su: psycopg.Connection, clean: None
) -> None:
    r = owner.c.post(BASE, json=quote(pc8_db, 1, "1500", 500_000))
    assert r.status_code == 403
    assert su.execute("SELECT count(*) FROM core.insurance_quote").fetchone() == (0,)


# ------------------------------------------------------------------------------------------ entry


def test_a_quote_is_one_change_set_with_an_audit_row(
    owner: Person, pc8_db: dict, su: psycopg.Connection, clean: None
) -> None:
    r = owner.post(BASE, quote(pc8_db, 1, "1500.00", 500_000, note="  agent used 500k  "))
    assert r.status_code == 201, r.text
    made = r.json()
    row = su.execute(
        "SELECT listing_id, carrier, line, dwelling_limit, deductible, liability_limit, premium, note,"
        "       created_by, updated_by, hidden_at FROM core.insurance_quote WHERE id = %s",
        (made["id"],),
    ).fetchone()
    actor = f"user:{owner.id}"
    assert row == (
        pc8_db["listing"][1], "Test Carrier 1", "ho3", 500_000, 1000, 300_000, Decimal("1500.00"),
        "agent used 500k", actor, actor, None,
    )  # fmt: skip
    cs = su.execute(
        "SELECT actor, origin FROM ops.change_set WHERE id = %s", (made["change_set_id"],)
    ).fetchone()
    assert cs == (actor, "explorer")
    audit = su.execute(
        "SELECT table_name, row_id, action, actor FROM ops.audit_log WHERE change_set_id = %s",
        (made["change_set_id"],),
    ).fetchall()
    assert audit == [("core.insurance_quote", str(made["id"]), "insert", actor)]
    # One quote does not calibrate the area.
    area = made["calibration"]["areas"]["49035"]
    assert (area["state"], area["quotes"], area["k_area"], area["status"]) == (
        "not_calibrated", 1, None, "Not calibrated",
    )  # fmt: skip
    assert made["stale"] is False
    shown = made["quotes"][0]
    assert shown["address_line"] == "1 Quote St" and shown["used"] is True and shown["county_fips"] == "49035"


def test_the_form_refuses_bad_values(
    owner: Person, pc8_db: dict, su: psycopg.Connection, clean: None
) -> None:
    assert owner.post(BASE, quote(pc8_db, 1, "1500", None)).status_code == 422  # HO-3 with no limit
    assert owner.post(BASE, quote(pc8_db, 1, "0", 500_000)).status_code == 422
    assert owner.post(BASE, quote(pc8_db, 1, "-5", 500_000)).status_code == 422
    assert owner.post(BASE, quote(pc8_db, 1, "1500", 0)).status_code == 422
    assert owner.post(BASE, quote(pc8_db, 1, "1500", 500_000, carrier="   ")).status_code == 422
    assert owner.post(BASE, quote(pc8_db, 1, "1500", 500_000, quoted_on="2099-01-01")).status_code == 422
    assert owner.post(BASE, quote(pc8_db, 1, "1500", 500_000, line="auto")).status_code == 422
    assert owner.post(BASE, quote(pc8_db, 1, "1500", 500_000, note="x" * 1001)).status_code == 422
    r = owner.post(BASE, {**quote(pc8_db, 1, "1500", 500_000), "listing_id": 999_999_999})
    assert r.status_code == 404
    assert su.execute("SELECT count(*) FROM core.insurance_quote").fetchone() == (0,)
    assert setting(su, "insurance.k_area") is None


def test_the_listing_label_gives_the_address(owner: Person, pc8_db: dict) -> None:
    r = owner.get(f"{BASE}/listing/{pc8_db['listing'][5]}")
    assert r.status_code == 200
    assert r.json() == {
        "id": pc8_db["listing"][5], "address_line": "5 Quote St", "city": "Boise", "state": "ID"
    }  # fmt: skip
    assert owner.get(f"{BASE}/listing/999999999").status_code == 404


# ------------------------------------------------------------------------------------------ calibration


def test_three_quotes_with_different_limits_give_the_median_ratio(
    owner: Person, pc8_db: dict, su: psycopg.Connection, clean: None
) -> None:
    made = add_three(owner, pc8_db)
    # Two quotes: no factor.
    assert made[1]["calibration"]["areas"]["49035"]["state"] == "not_calibrated"
    assert made[1]["calibration"]["areas"]["49035"]["k_area"] is None
    want = expected_k(pc8_db)
    area = made[2]["calibration"]["areas"]["49035"]
    assert area["state"] == "calibrated" and area["quotes"] == 3
    assert area["k_area"] == pytest.approx(float(want), abs=0.0002)
    assert area["status"] == "Calibrated with 3 quotes, 2026-11"
    assert area["rule"] in (1, 2, 3, 4) and len(area["checks"]) == 3
    # The setting of PC-7 holds the factor of this county only.
    assert setting(su, "insurance.k_area") == {"49035": area["k_area"]}
    stored = setting(su, "insurance.calibration")
    assert stored["areas"]["49035"]["k_area"] == area["k_area"]
    assert stored["areas"]["16001"]["state"] == "not_calibrated"
    assert stored["areas"]["49049"]["state"] == "not_calibrated"
    by = su.execute("SELECT updated_by FROM ops.setting WHERE key = 'insurance.k_area'").fetchone()
    assert by == (f"user:{owner.id}",)
    # The ratio of each quote in the list is the ratio of step 6.
    ratios = {q["listing_id"]: q["ratio"] for q in made[2]["quotes"]}
    for n, premium, limit in THREE:
        step6 = Fraction(premium) / limit / model_rate(pc8_db, n)
        assert ratios[pc8_db["listing"][n]] == pytest.approx(float(step6), abs=0.0002)


def test_the_stored_rule_is_the_rule_of_section_6_5(
    owner: Person, pc8_db: dict, su: psycopg.Connection, clean: None
) -> None:
    add_three(owner, pc8_db)
    snap = _arun(pc8_db["dsn"], cal.snapshot)
    area = snap.areas["49035"]
    assert area.decision is not None
    # Listings 1 and 2 have a Redfin estimate. Listing 3 has none.
    assert area.decision.redfin_quotes == 2 and area.decision.quotes == 3
    assert [c.redfin_error is not None for c in area.checks] == [True, True, False]
    stored = setting(su, "insurance.calibration")["areas"]["49035"]
    assert stored["rule"] == area.decision.rule
    assert stored["primary"] == area.decision.primary
    assert stored["low_confidence"] == area.decision.low_confidence
    assert stored["redfin_quotes"] == 2


def test_the_estimate_of_pc_7_applies_the_factor(
    owner: Person, pc8_db: dict, su: psycopg.Connection, clean: None
) -> None:
    ids = [pc8_db["listing"][n] for n in (1, 4, 5)]

    async def compute(conn: psycopg.AsyncConnection) -> None:
        await ins.compute_estimates(conn, ids)

    _arun(pc8_db["dsn"], compute)
    before = dict(
        su.execute("SELECT listing_id, ho3_mid FROM core.insurance_estimate WHERE NOT calibrated").fetchall()
    )
    assert set(before) == set(ids)
    made = add_three(owner, pc8_db)
    k = made[2]["calibration"]["areas"]["49035"]["k_area"]
    _arun(pc8_db["dsn"], compute)
    after = {
        r[0]: r[1:]
        for r in su.execute("SELECT listing_id, ho3_mid, calibrated, k_area FROM core.insurance_estimate")
    }
    for n in (1, 4):  # Salt Lake County: calibrated.
        mid, calibrated, k_row = after[pc8_db["listing"][n]]
        assert calibrated and float(k_row) == pytest.approx(k)
        assert mid == pytest.approx(before[pc8_db["listing"][n]] * k, abs=1)
    # Ada County has no quote. Its estimate does not change.
    assert after[pc8_db["listing"][5]] == (before[pc8_db["listing"][5]], False, None)


def test_a_calculation_with_no_change_does_not_touch_the_factor_setting(
    owner: Person, pc8_db: dict, su: psycopg.Connection, clean: None
) -> None:
    add_three(owner, pc8_db)
    q = "SELECT key, updated_at FROM ops.setting WHERE key LIKE 'insurance.%'"
    before = dict(su.execute(q).fetchall())
    r = owner.post(f"{BASE}/recalculate")
    assert r.status_code == 200 and r.json()["stale"] is False
    # The estimate job of PC-7 calculates each estimate again when insurance.k_area changes.
    assert dict(su.execute(q).fetchall()) == before
    # A quote in another area changes the status, but not the factors.
    assert owner.post(BASE, quote(pc8_db, 5, "1400", 480_000)).status_code == 201
    after = dict(su.execute(q).fetchall())
    assert after["insurance.k_area"] == before["insurance.k_area"]
    assert after["insurance.calibration"] > before["insurance.calibration"]
    assert setting(su, "insurance.calibration")["areas"]["16001"]["quotes"] == 1


def test_a_hidden_quote_does_not_count(
    owner: Person, wife: Person, pc8_db: dict, su: psycopg.Connection, clean: None
) -> None:
    made = add_three(owner, pc8_db)
    qid = made[0]["id"]
    # The member can also hide a quote. The row is not a personal row.
    r = wife.post(f"{BASE}/{qid}/hide")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["changed"] is True
    area = body["calibration"]["areas"]["49035"]
    assert (area["state"], area["quotes"], area["k_area"]) == ("not_calibrated", 2, None)
    assert setting(su, "insurance.k_area") == {}
    hidden = next(q for q in body["quotes"] if q["id"] == qid)
    assert hidden["hidden"] is True and hidden["used"] is False and hidden["skip_reason"] == "hidden"
    row = su.execute("SELECT hidden_by FROM core.insurance_quote WHERE id = %s", (qid,)).fetchone()
    assert row == (f"user:{wife.id}",)
    r = owner.post(f"{BASE}/{qid}/unhide")
    assert r.status_code == 200
    assert r.json()["calibration"]["areas"]["49035"]["state"] == "calibrated"
    assert setting(su, "insurance.k_area") == {"49035": made[2]["calibration"]["areas"]["49035"]["k_area"]}
    assert owner.post(f"{BASE}/999999999/hide").status_code == 404


def test_flood_quotes_and_listings_with_no_model_value_do_not_count(
    owner: Person, pc8_db: dict, su: psycopg.Connection, clean: None
) -> None:
    add_three(owner, pc8_db)
    k = setting(su, "insurance.k_area")
    # A flood quote and an earthquake quote need no dwelling limit.
    r = owner.post(BASE, quote(pc8_db, 4, "700", None, line="flood"))
    assert r.status_code == 201, r.text
    assert owner.post(BASE, quote(pc8_db, 4, "900", 300_000, line="earthquake")).status_code == 201
    # Listing 6 is a lot. The model gives no HO-3 value.
    r = owner.post(BASE, quote(pc8_db, 6, "9000", 100_000))
    assert r.status_code == 201, r.text
    body = r.json()
    reasons = {(q["line"], q["listing_id"]): q["skip_reason"] for q in body["quotes"]}
    assert reasons[("flood", pc8_db["listing"][4])] == "not_ho3"
    assert reasons[("earthquake", pc8_db["listing"][4])] == "not_ho3"
    assert reasons[("ho3", pc8_db["listing"][6])] == "no_model_value"
    area = body["calibration"]["areas"]["49035"]
    assert area["quotes"] == 3 and area["skipped"] == {"no_model_value": 1}
    assert setting(su, "insurance.k_area") == k


def test_a_direct_edit_makes_the_calibration_stale_until_the_next_calculation(
    owner: Person, pc8_db: dict, su: psycopg.Connection, clean: None
) -> None:
    made = add_three(owner, pc8_db)
    old = made[2]["calibration"]["areas"]["49035"]["k_area"]
    # The generic explorer edit changes a premium. It does not calculate.
    r = owner.post(
        "/api/explorer/tables/core/insurance_quote/edit",
        {"key": {"id": made[2]["id"]}, "values": {"premium": 2600}},
    )
    assert r.status_code == 200, r.text
    shown = owner.get(BASE).json()
    assert shown["stale"] is True
    assert shown["calibration"]["areas"]["49035"]["k_area"] == old
    r = owner.post(f"{BASE}/recalculate")
    assert r.status_code == 200
    body = r.json()
    assert body["stale"] is False
    assert body["calibration"]["areas"]["49035"]["k_area"] != old
    assert owner.get(BASE).json()["stale"] is False


def test_an_undo_of_the_entry_hides_the_quote(
    owner: Person, pc8_db: dict, su: psycopg.Connection, clean: None
) -> None:
    made = add_three(owner, pc8_db)
    r = owner.post(f"/api/changes/{made[2]['change_set_id']}/undo")
    assert r.status_code == 200, r.text
    row = su.execute(
        "SELECT hidden_at IS NOT NULL FROM core.insurance_quote WHERE id = %s", (made[2]["id"],)
    ).fetchone()
    assert row == (True,)
    assert owner.get(BASE).json()["stale"] is True
    body = owner.post(f"{BASE}/recalculate").json()
    assert body["calibration"]["areas"]["49035"]["state"] == "not_calibrated"
    assert setting(su, "insurance.k_area") == {}


# ------------------------------------------------------------------------------------------ review fixes


def _insert_quote(pc8_db: dict, n: int, premium: str, limit: int) -> tuple[str, tuple[Any, ...]]:
    return (
        "INSERT INTO core.insurance_quote (listing_id, carrier, quoted_on, line, dwelling_limit, premium,"
        " created_by, updated_by) VALUES (%s, %s, '2026-11-10', 'ho3', %s, %s, 'user:1', 'user:1')",
        (pc8_db["listing"][n], f"Test Carrier {n}", limit, premium),
    )


def test_a_calculation_takes_the_lock_before_it_reads_the_quotes(
    pc8_db: dict, su: psycopg.Connection, clean: None
) -> None:
    """Two calculations at the same time: the second one must read the quotes after the first one ends.

    The test holds the calibration lock, starts a calculation and then stores the third quote.
    The calculation must wait for the lock. Thus its snapshot includes the third quote.
    No setting row exists at the start, so a row lock can lock nothing.
    """
    for n, premium, limit in THREE[:2]:
        su.execute(*_insert_quote(pc8_db, n, premium, limit))
    assert setting(su, "insurance.calibration") is None

    async def go() -> None:
        dsn = pc8_db["dsn"]
        async with (
            await psycopg.AsyncConnection.connect(dsn) as holder,
            await psycopg.AsyncConnection.connect(dsn, autocommit=True) as worker,
        ):
            await cal.take_calibration_lock(holder)
            task = asyncio.create_task(cal.recalculate(worker, "user:1"))
            waits = False
            for _ in range(200):
                cur = await holder.execute(
                    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
                )
                row = await cur.fetchone()
                if row and row[0]:
                    waits = True
                    break
                if task.done():
                    break
                await asyncio.sleep(0.05)
            if not waits:
                task.cancel()
                pytest.fail("The calculation did not wait for the calibration lock.")
            n, premium, limit = THREE[2]
            await holder.execute(*_insert_quote(pc8_db, n, premium, limit))
            await holder.commit()
            await asyncio.wait_for(task, timeout=30)

    asyncio.run(go())
    area = setting(su, "insurance.calibration")["areas"]["49035"]
    assert area["state"] == "calibrated" and area["quotes"] == 3
    assert area["k_area"] == pytest.approx(float(expected_k(pc8_db)), abs=0.0002)
    assert setting(su, "insurance.k_area") == {"49035": area["k_area"]}


def test_a_failed_calculation_does_not_fail_the_save(
    owner: Person, pc8_db: dict, su: psycopg.Connection, clean: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(conn: Any, actor: str) -> Any:
        raise ins.InsuranceModelError("The table ref.insurance_param has no row (test).")

    monkeypatch.setattr(cal, "recalculate", broken)
    body = quote(pc8_db, 1, "1500.00", 500_000)
    r = owner.post(BASE, body)
    # The quote is stored. The page must close the form, so the status is 201.
    assert r.status_code == 201, r.text
    made = r.json()
    assert made["calibration_error"] == "The table ref.insurance_param has no row (test)."
    assert "quotes" not in made and "calibration" not in made
    row = su.execute("SELECT id FROM core.insurance_quote").fetchall()
    assert row == [(made["id"],)]
    audit = su.execute(
        "SELECT count(*) FROM ops.audit_log WHERE change_set_id = %s", (made["change_set_id"],)
    ).fetchone()
    assert audit == (1,)
    # A second Save of the same form does not store the quote again.
    assert owner.post(BASE, body).status_code == 409
    assert su.execute("SELECT count(*) FROM core.insurance_quote").fetchone() == (1,)
    # The other routes keep status 503, because a second call of them changes nothing.
    assert owner.post(f"{BASE}/recalculate").status_code == 503
    assert owner.post(f"{BASE}/{made['id']}/hide").status_code == 503


def test_the_form_refuses_a_duplicate_quote(
    owner: Person, wife: Person, pc8_db: dict, su: psycopg.Connection, clean: None
) -> None:
    def count() -> int:
        return su.execute("SELECT count(*) FROM core.insurance_quote").fetchone()[0]  # type: ignore[index]

    first = owner.post(BASE, quote(pc8_db, 1, "1500.00", 500_000))
    assert first.status_code == 201, first.text
    sets = su.execute("SELECT count(*) FROM ops.change_set").fetchone()
    # Same listing, carrier, date and line: refused, also with other values and from the other person.
    r = owner.post(BASE, quote(pc8_db, 1, "1500.00", 500_000))
    assert r.status_code == 409
    assert str(first.json()["id"]) in r.json()["detail"]
    assert wife.post(BASE, quote(pc8_db, 1, "1650.00", 520_000)).status_code == 409
    other_case = quote(pc8_db, 1, "1500.00", 500_000, carrier="  test CARRIER 1 ")
    assert owner.post(BASE, other_case).status_code == 409
    assert count() == 1
    # A refused quote makes no change set.
    assert su.execute("SELECT count(*) FROM ops.change_set").fetchone() == sets
    # A different carrier, date, line or listing is a different quote.
    assert owner.post(BASE, quote(pc8_db, 1, "1500.00", 500_000, carrier="Other Carrier")).status_code == 201
    assert owner.post(BASE, quote(pc8_db, 1, "1500.00", 500_000, quoted_on="2026-11-09")).status_code == 201
    assert owner.post(BASE, quote(pc8_db, 1, "700.00", None, line="flood")).status_code == 201
    assert owner.post(BASE, quote(pc8_db, 2, "1500.00", 500_000, carrier="Test Carrier 1")).status_code == 201
    assert count() == 5
    # A hidden quote does not block a new entry.
    assert owner.post(f"{BASE}/{first.json()['id']}/hide").status_code == 200
    again = owner.post(BASE, quote(pc8_db, 1, "1510.00", 500_000))
    assert again.status_code == 201, again.text
    # The hidden quote cannot come back while the new quote shows.
    r = owner.post(f"{BASE}/{first.json()['id']}/unhide")
    assert r.status_code == 409
    assert su.execute(
        "SELECT hidden_at IS NOT NULL FROM core.insurance_quote WHERE id = %s", (first.json()["id"],)
    ).fetchone() == (True,)
    assert count() == 6


# ------------------------------------------------------------------------------------------ roles


def test_only_the_app_role_can_store_the_calibration(
    pc8_db: dict, su: psycopg.Connection, clean: None
) -> None:
    def dsn(role: str) -> str:
        return make_conninfo(
            host=pc8_db["host"], port=pc8_db["port"], dbname=pc8_db["name"], user=role, password=ROLE_PASSWORD
        )

    async def go(conn: psycopg.AsyncConnection) -> None:
        await cal.recalculate(conn, "user:1")

    _arun(dsn("scout_app"), go)
    stored = setting(su, "insurance.calibration")
    assert stored is not None
    # The calibration lock needs no write grant. A calculation with a value to store needs the grant.
    su.execute("DELETE FROM ops.setting WHERE key = 'insurance.calibration'")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _arun(dsn("scout_explorer"), go)
    assert setting(su, "insurance.calibration") is None


def test_the_module_imports_no_http_client() -> None:
    import sys

    import scout.explorer.quote_routes  # noqa: F401

    source = Path(cal.__file__).read_text(encoding="utf-8")
    assert "scout.egress" not in source and "httpx" not in source
    assert "scout.records.calibrate" in sys.modules
