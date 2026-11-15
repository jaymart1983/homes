"""Fixtures of the mail tests. The database tests of M3 use the test database of the worker tests.

The fixtures "database" and "db" come from tests/jobs/conftest.py. They run only when SCOUT_TEST_PG_URL
is set. scout/ops/ci/mail-ingest.sh starts the server and sets the variable.
"""

from tests.jobs.conftest import database, db  # noqa: F401
