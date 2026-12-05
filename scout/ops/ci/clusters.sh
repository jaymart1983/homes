#!/usr/bin/env bash
# Amenity clusters (work packages AI-11a and CLU-02). Database tests of scout/tests/jobs/test_ai_11a_clusters_db.py
# and scout/tests/jobs/test_clu_02_cluster_groups_db.py
# on an empty postgis:16-3.6 server: the function core.amenity_clusters(), the stored clusters,
# the recompute job and the view core.listing_cluster. The job sends no request.
#
# Environment:
#   CI_TAG            Unique suffix for names. Default: ai-11a-<process id>.
#   CLUSTERS_DB_PORT  Local port of the test server on 127.0.0.1. Default: 55800.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

CI_TAG="$(tr 'A-Z_' 'a-z-' <<<"${CI_TAG:-ai-11a-$$}")"
CLUSTERS_DB_PORT="${CLUSTERS_DB_PORT:-55800}"

name="pg-$CI_TAG"
pw="ci-only-$RANDOM$RANDOM"
ready=0
rc=0
log "Start $name from $POSTGIS_IMAGE on 127.0.0.1:$CLUSTERS_DB_PORT."
docker run -d --name "$name" --platform "${PG_PLATFORM:-linux/amd64}" -p "127.0.0.1:$CLUSTERS_DB_PORT:5432" \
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
  SCOUT_TEST_PG_URL="postgresql://postgres:$pw@127.0.0.1:$CLUSTERS_DB_PORT/postgres" SCOUT_TEST_REQUIRE_DB=1 \
    uv run --locked pytest tests/jobs/test_ai_11a_clusters_db.py tests/jobs/test_clu_02_cluster_groups_db.py -q
) || rc=$?
docker rm -f -v "$name" >/dev/null 2>&1 || true
trap - EXIT
[[ $rc -eq 0 ]] || fail "The amenity cluster database tests failed."
log "PASS: the amenity cluster database tests (density fixture, Your rule fixture, two areas, recompute, listing view)."
