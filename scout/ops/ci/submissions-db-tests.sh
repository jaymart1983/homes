#!/usr/bin/env bash
# Submission database tests of work package SUB-01 (send_to_scout, parser job, handlers, caps, undo).
# The script starts an empty postgis:16-3.6 server on a local port, runs the tests in scout/tests/submissions
# with SCOUT_TEST_PG_URL, and removes the container at the end.
#
# Environment:
#   CI_TAG        Unique suffix for the container name. Default: "ci-<process id>".
#   SUB_DB_PORT   Local port for the test server. Default: 55437. The port binds to 127.0.0.1 only.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

CI_TAG="${CI_TAG:-ci-$$}"
PG_NAME="pg-sub-$CI_TAG"
SUB_DB_PORT="${SUB_DB_PORT:-55437}"
PG_PASSWORD="ci-only-$RANDOM$RANDOM"

cleanup() {
  docker rm -f -v "$PG_NAME" >/dev/null 2>&1 || true
}
trap cleanup EXIT

log "Start $PG_NAME from $POSTGIS_IMAGE on 127.0.0.1:$SUB_DB_PORT."
docker run -d --name "$PG_NAME" --platform "${PG_PLATFORM:-linux/amd64}" -p "127.0.0.1:$SUB_DB_PORT:5432" \
  -e POSTGRES_PASSWORD="$PG_PASSWORD" "$POSTGIS_IMAGE" >/dev/null
ready=0
for i in $(seq 1 120); do
  # The init server listens on no TCP port. A TCP probe succeeds only on the final server.
  if docker exec "$PG_NAME" pg_isready -q -h 127.0.0.1 -U postgres 2>/dev/null; then
    log "The database is ready after about $i seconds."
    ready=1
    break
  fi
  sleep 1
done
if [[ $ready -ne 1 ]]; then
  docker logs "$PG_NAME" | tail -20 >&2
  fail "The database did not start in 120 seconds."
fi

cd "$SCOUT_DIR"
uv sync --locked
SCOUT_TEST_PG_URL="postgresql://postgres:$PG_PASSWORD@127.0.0.1:$SUB_DB_PORT/postgres" \
  SCOUT_TEST_REQUIRE_DB=1 \
  uv run --locked pytest tests/submissions -q
log "The submission database tests passed."
