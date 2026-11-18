"""Static checks of the S4 migrations 1240 and 1241 (AIR-PLAN S4). migrations.sh applies them to a database.

- 1240 creates exactly the Files tables. 1241 creates exactly ops.user_contact.
- No new table is in the scout_readonly list. The coordinator adds them in the integration migration.
- Each table has the grants for the app, the worker and the explorer.
- No migration holds an email address. The coordinator seeds the persons.
- The username CHECK accepts an email address. The provider row cloudflare-email is off after install.
"""

import re
from pathlib import Path

DB_DIR = Path(__file__).resolve().parents[2] / "db"
FILES = DB_DIR / "migrations" / "1240_files.sql"
CONTACT = DB_DIR / "migrations" / "1241_user_contact.sql"
READONLY = DB_DIR / "readonly-tables.txt"
CREATE_TABLE = re.compile(r"^\s*CREATE\s+TABLE\s+([a-z_][a-z0-9_.]*)", re.I | re.M)
ADDRESS = re.compile(r"[a-z0-9._%+-]+@[a-z0-9-]+\.[a-z]{2,}", re.I)

FILE_TABLES = {"core.file", "core.file_note", "core.file_review", "core.file_comment", "core.file_seen"}


def _up(path: Path) -> str:
    return path.read_text(encoding="utf-8").split("-- migrate:down", 1)[0]


def test_each_migration_creates_exactly_its_tables() -> None:
    assert set(CREATE_TABLE.findall(_up(FILES))) == FILE_TABLES
    assert set(CREATE_TABLE.findall(_up(CONTACT))) == {"ops.user_contact"}


def test_new_tables_are_not_in_the_readonly_list() -> None:
    names = {line.split("#", 1)[0].strip() for line in READONLY.read_text(encoding="utf-8").splitlines()}
    assert not (FILE_TABLES | {"ops.user_contact"}) & names
    for path in (FILES, CONTACT):
        assert "TO scout_readonly" not in _up(path), path.name


def test_grants_cover_the_roles() -> None:
    up = _up(FILES)
    for role in ("scout_app", "scout_worker", "scout_explorer"):
        assert role in up
    contact = _up(CONTACT)
    assert "GRANT SELECT ON ops.user_contact TO scout_worker;" in contact
    # The explorer never sees the address.
    assert (
        "GRANT SELECT (user_id, notify_email, notify_push, updated_at) ON ops.user_contact TO scout_explorer;"
        in contact
    )


def test_no_email_address_in_the_migrations() -> None:
    for path in (FILES, CONTACT):
        assert not ADDRESS.findall(path.read_text(encoding="utf-8")), path.name


def test_username_check_and_provider_row() -> None:
    up = _up(CONTACT)
    assert "CHECK (username ~ '^[a-z0-9_.+@-]{1,254}$')" in up
    assert re.search(r"'cloudflare-email', '[^']+', false, 'mail',\s+ARRAY\['api.cloudflare.com'\]", up)
    assert "ARRAY['/client/v4/accounts/']" in up
