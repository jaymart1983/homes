#!/usr/bin/env bash
# News feed job (work package NEWS-01). Database tests of the news connectors and the news API
# on an empty postgis:16-3.6 server: the feed table, the provider sync, the area rule, the daily request
# limits, the duplicate rule, hide, and the admin feed list.
# The tests use a mock feed server. No request leaves the computer.
#
# Environment:
#   CI_TAG        Unique suffix for names. Default: news-01-<process id>.
#   NEWS_DB_PORT  Local port of the test server on 127.0.0.1. Default: 55750.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

CI_TAG="$(tr 'A-Z_' 'a-z-' <<<"${CI_TAG:-news-01-$$}")"
NEWS_DB_PORT="${NEWS_DB_PORT:-55750}"

name="pg-$CI_TAG"
pw="ci-only-$RANDOM$RANDOM"
ready=0
rc=0
log "Start $name from $POSTGIS_IMAGE on 127.0.0.1:$NEWS_DB_PORT."
docker run -d --name "$name" --platform "${PG_PLATFORM:-linux/amd64}" -p "127.0.0.1:$NEWS_DB_PORT:5432" \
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
  SCOUT_TEST_PG_URL="postgresql://postgres:$pw@127.0.0.1:$NEWS_DB_PORT/postgres" SCOUT_TEST_REQUIRE_DB=1 \
    uv run --locked pytest tests/connectors/test_news_rss_db.py tests/app/test_news_01_api_db.py -q
) || rc=$?
docker rm -f -v "$name" >/dev/null 2>&1 || true
trap - EXIT
[[ $rc -eq 0 ]] || fail "The news feed database tests failed."
log "PASS: the news feed database tests (feed table, provider sync, area rule, daily limits, API)."
