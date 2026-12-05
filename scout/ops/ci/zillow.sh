#!/usr/bin/env bash
# Zillow job (work package Z-01). Database tests of scout/tests/zillow on an empty
# postgis:16-3.6 server: the Zillow sweep through scout.egress and the L2 budget (mock transport only),
# the match to Redfin listings, the Zillow-only listings, the price of each source and the import of the
# first-pull files with 0 requests. No test sends a request to the network.
#
# Environment:
#   CI_TAG           Unique suffix for names. Default: zillow-<process id>.
#   ZILLOW_DB_PORT  Local port of the test server on 127.0.0.1. Default: 55549.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

CI_TAG="$(tr 'A-Z_' 'a-z-' <<<"${CI_TAG:-zillow-$$}")"
ZILLOW_DB_PORT="${ZILLOW_DB_PORT:-55549}"

name="pg-$CI_TAG"
pw="ci-only-$RANDOM$RANDOM"
ready=0
rc=0
log "Start $name from $POSTGIS_IMAGE on 127.0.0.1:$ZILLOW_DB_PORT."
docker run -d --name "$name" --platform "${PG_PLATFORM:-linux/amd64}" -p "127.0.0.1:$ZILLOW_DB_PORT:5432" \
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
  SCOUT_TEST_PG_URL="postgresql://postgres:$pw@127.0.0.1:$ZILLOW_DB_PORT/postgres" SCOUT_TEST_REQUIRE_DB=1 \
    uv run --locked pytest tests/zillow -q
) || rc=$?
docker rm -f -v "$name" >/dev/null 2>&1 || true
trap - EXIT
[[ $rc -eq 0 ]] || fail "The Zillow database tests failed."
log "PASS: the Zillow database tests (sweep, match, Zillow-only listings, prices, import)."
