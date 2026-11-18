"""Static checks of the S5 Saved Areas migration (AIR-PLAN section 4, "S5 Map").

scout/ops/ci/migrations.sh applies the file to a real database and runs the migration rule.
tests/app/test_saved_areas_db.py checks the table through the API.
"""

import re
from pathlib import Path

from tests.db.test_migration_files import _created_tables, _up_part

SCOUT_DIR = Path(__file__).resolve().parents[2]
MIGRATIONS = SCOUT_DIR / "db" / "migrations"
READONLY_LIST = SCOUT_DIR / "db" / "readonly-tables.txt"
FILE = MIGRATIONS / "1220_saved_areas.sql"


def _up() -> str:
    return _up_part(FILE.read_text())


def test_the_file_is_in_the_s5_number_range() -> None:
    assert FILE.exists()
    # A later file can change the table (for example 1300_air_saved_area.sql). Only S5 creates it.
    for path in MIGRATIONS.glob("*.sql"):
        if any("saved_area" in name for name in _created_tables(path)):
            assert 1220 <= int(path.name.split("_", 1)[0]) <= 1239, path.name


def test_it_creates_only_core_saved_area() -> None:
    assert _created_tables(FILE) == {"core.saved_area"}


def test_columns_and_checks() -> None:
    body = re.search(r"CREATE TABLE core\.saved_area \((.*?)\n\);", _up(), re.S)
    assert body
    text = body.group(1)
    for col in ("id", "user_id", "name", "geom", "source", "sort", "created_at", "updated_at", "deleted_at"):
        assert re.search(rf"^\s*{col}\s", text, re.M), col
    assert "REFERENCES auth.app_user(id)" in text
    assert "geography(Polygon, 4326) NOT NULL" in text
    assert "BETWEEN 1 AND 60" in text
    assert "'bounds', 'drawn', 'seed'" in text


def test_indexes() -> None:
    up = _up()
    assert re.search(r"UNIQUE INDEX \w+ ON core\.saved_area \(lower\(name\)\) WHERE deleted_at IS NULL", up)
    assert re.search(r"INDEX \w+ ON core\.saved_area USING gist \(geom\)", up)


def test_comment_on_each_column() -> None:
    up = _up()
    assert "COMMENT ON TABLE core.saved_area IS" in up
    for col in ("id", "user_id", "name", "geom", "source", "sort", "created_at", "updated_at", "deleted_at"):
        assert f"COMMENT ON COLUMN core.saved_area.{col} IS" in up, col


def test_grants_and_no_readonly_grant() -> None:
    up = _up()
    assert "ALTER TABLE core.saved_area OWNER TO scout_owner;" in up
    assert "GRANT SELECT, INSERT, UPDATE ON core.saved_area TO scout_app;" in up
    assert "GRANT SELECT ON core.saved_area TO scout_worker, scout_explorer;" in up
    # The integration migration adds scout_readonly and the list line (AIR-PLAN section 2).
    assert "scout_readonly" not in re.sub(r"--.*", "", up)
    assert "core.saved_area" not in READONLY_LIST.read_text()


def test_seed_rows_utah_and_boise() -> None:
    up = _up()
    assert re.search(r"\('Utah', ST_MakeEnvelope\(", up)
    assert re.search(r"\('Boise', ST_MakeEnvelope\(", up)


def test_down_drops_the_table() -> None:
    down = FILE.read_text().split("-- migrate:down", 1)[1]
    assert "DROP TABLE IF EXISTS core.saved_area;" in down
