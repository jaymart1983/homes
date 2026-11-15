#!/usr/bin/env bash
# Alert parser (work package M9): database tests of the alert parser run.
#
# The script starts an empty postgis:16-3.6 server and runs this test file as the role scout_worker:
#   scout/tests/mail/test_m9_alert_run.py  The acceptance checks of the M9 row on synthetic messages:
#                                          address and price for 95 percent or more of the listings, zero
#                                          requests to a portal or a tracking host, one parse_failed row
#                                          for an unknown layout, zero new rows in a second run, zero rows
#                                          for a forged alert in Quarantine, and the match rules.
# The parser tests with no database run in python.sh. The mail link API tests run in app-db-tests.sh.
# The queue job tests run in worker.sh. The browser tests are scout/web/e2e/mail-links.spec.ts.
#
# Environment:
#   CI_TAG              Unique suffix for names. Default: m9-<process id>.
#   MAIL_ALERTS_DB_PORT Local port of the test server on 127.0.0.1. Default: 55534.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

CI_TAG="$(tr 'A-Z_' 'a-z-' <<<"${CI_TAG:-m9-$$}")"
PORT="${MAIL_ALERTS_DB_PORT:-55534}"
name="pg-alerts-$CI_TAG"
pw="ci-only-$RANDOM$RANDOM"
ready=0
rc=0

log "Start $name from $POSTGIS_IMAGE on 127.0.0.1:$PORT."
docker run -d --name "$name" --platform "${PG_PLATFORM:-linux/amd64}" -p "127.0.0.1:$PORT:5432" \
  -e POSTGRES_PASSWORD="$pw" "$POSTGIS_IMAGE" >/dev/null
# Remove only the container that this script started, with its anonymous data volume.
# shellcheck disable=SC2064
trap "docker rm -fv '$name' >/dev/null 2>&1 || true" EXIT
for _ in $(seq 1 120); do
  if docker exec "$name" pg_isready -q -h 127.0.0.1 -U postgres 2>/dev/null; then
    ready=1
    break
  fi
  sleep 1
done
[[ $ready -eq 1 ]] || { docker logs "$name" | tail -20 >&2; fail "The test database did not start in 120 seconds."; }
(
  cd "$SCOUT_DIR"
  uv sync --locked
  SCOUT_TEST_PG_URL="postgresql://postgres:$pw@127.0.0.1:$PORT/postgres" SCOUT_TEST_REQUIRE_DB=1 \
    uv run --locked pytest tests/mail/test_m9_alert_run.py -q
) || rc=$?
[[ $rc -eq 0 ]] || fail "The alert parser database tests failed."
log "PASS: the alert parser database tests (parse share, no outside request, parse_failed, 0 new rows, Quarantine)."
