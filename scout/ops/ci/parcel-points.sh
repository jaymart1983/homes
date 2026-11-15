#!/usr/bin/env bash
# Residential parcel points (work package AI-9). Database tests of scout/tests/connectors/test_parcel_points_db.py
# on an empty postgis:16-3.6 server: paged import over many runs, request limits, shrink guard,
# row count check, one run for each source at one time, held cycle at the request limit,
# the point inside each polygon, the Lehi unit rule and the Ada County files.
# The tests use mock servers. No request leaves the computer.
#
# Environment:
#   CI_TAG                Unique suffix for names. Default: ai-9-<process id>.
#   PARCEL_POINTS_DB_PORT Local port of the test server on 127.0.0.1. Default: 55786.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

CI_TAG="$(tr 'A-Z_' 'a-z-' <<<"${CI_TAG:-ai-9-$$}")"
PARCEL_POINTS_DB_PORT="${PARCEL_POINTS_DB_PORT:-55786}"

name="pg-$CI_TAG"
pw="ci-only-$RANDOM$RANDOM"
ready=0
rc=0
log "Start $name from $POSTGIS_IMAGE on 127.0.0.1:$PARCEL_POINTS_DB_PORT."
docker run -d --name "$name" --platform "${PG_PLATFORM:-linux/amd64}" -p "127.0.0.1:$PARCEL_POINTS_DB_PORT:5432" \
  -e POSTGRES_PASSWORD="$pw" "$POSTGIS_IMAGE" >/dev/null
# Remove only the container that this script started.
# shellcheck disable=SC2064
trap "docker rm -f -v '$name' >/dev/null 2>&1 || true" EXIT
for i in $(seq 1 120); do
  if docker exec "$name" pg_isready -q -h 127.0.0.1 -U postgres 2>/dev/null; then
    ready=1
    break
  fi
  sleep 1
done
[[ $ready -eq 1 ]] || { docker logs "$name" | tail -20 >&2; fail "The test database did not start in 120 seconds."; }
log "The database is ready after about $i seconds."
(
  cd "$SCOUT_DIR"
  uv sync --locked
  SCOUT_TEST_PG_URL="postgresql://postgres:$pw@127.0.0.1:$PARCEL_POINTS_DB_PORT/postgres" SCOUT_TEST_REQUIRE_DB=1 \
    uv run --locked pytest tests/connectors/test_parcel_points_db.py tests/connectors/test_parcel_points_unit.py -q
) || rc=$?
docker rm -f -v "$name" >/dev/null 2>&1 || true
trap - EXIT
[[ $rc -eq 0 ]] || fail "The parcel point tests failed."
log "PASS: the parcel point tests (paged import, request limits, guards, run lock, Lehi units, Ada files)."
