#!/usr/bin/env bash
# Mail ingest job (work package M3): database tests of the ingest run and of the queue job.
#
# The script starts an empty postgis:16-3.6 server and runs these tests as the role scout_worker:
#   scout/tests/mail/test_ingest.py       The acceptance checks of the M3 row: 100 messages and 0 duplicates,
#                                         two runs at the same time, a forced stop after SMTP 250, 1,200
#                                         objects, Held after a 5xx reply, a 2-hour stop of the mail server,
#                                         forged headers and forged alerts.
#   scout/tests/jobs/test_m3_mail_job.py  The queue "mail", the timer and the settings.
# The tests with no database (edge verdict, R2 store, SMTP transport, JMAP mailbox) run in python.sh.
# The check against a real Stalwart server is scout/ops/ci/mail-ingest-live.sh.
#
# Environment:
#   CI_TAG              Unique suffix for names. Default: m3-<process id>.
#   MAIL_INGEST_DB_PORT Local port of the test server on 127.0.0.1. Default: 55533.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

CI_TAG="$(tr 'A-Z_' 'a-z-' <<<"${CI_TAG:-m3-$$}")"
PORT="${MAIL_INGEST_DB_PORT:-55533}"
name="pg-$CI_TAG"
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
    uv run --locked pytest tests/mail/test_ingest.py tests/jobs/test_m3_mail_job.py -q
) || rc=$?
[[ $rc -eq 0 ]] || fail "The mail ingest database tests failed."
log "PASS: the mail ingest database tests (no loss, 0 duplicates, lock, Held, forged headers, queue job)."
