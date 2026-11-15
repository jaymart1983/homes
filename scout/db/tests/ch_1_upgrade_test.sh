#!/usr/bin/env bash
# Upgrade test of work package CH-1 (subsystem-shared-chat.md section 5.1, PLAN.md section 13.7 row CH-1).
# The test applies each migration before CH-1 and writes rows like a running system:
# a typed note, a pinned note of CH-0 without a message, and a parser usage row without a message.
# Then it applies the CH-1 migration, runs scout/db/tests/ch_1_chat.sql, the down step and the up step again.
#
# Usage:
#   scout/db/tests/ch_1_upgrade_test.sh
#
# Environment:
#   CI_TAG  Unique suffix for the container and network names. Default: "ch-1-<process id>".
#
# The script needs Docker. It publishes no host port. It removes its container and network at the end.
set -euo pipefail
# shellcheck source=../../ops/ci/lib.sh
source "$(dirname "$0")/../../ops/ci/lib.sh"

CI_TAG="${CI_TAG:-ch-1-$$}"
PG_NAME="pg-$CI_TAG"
NET_NAME="net-$CI_TAG"
PG_PASSWORD="ci-only-$RANDOM$RANDOM"
WORK_DIR="$(mktemp -d)"
DB=scoutguide

CH_1_FILE="$(cd "$SCOUT_DIR/db/migrations" && ls -- *_ch_1_*.sql)"
[[ -n "$CH_1_FILE" ]] || fail "No CH-1 migration file exists in scout/db/migrations."

cleanup() {
  docker rm -f -v "$PG_NAME" "dbmate-$CI_TAG" >/dev/null 2>&1 || true
  docker network rm "$NET_NAME" >/dev/null 2>&1 || true
  rm -rf "$WORK_DIR"
}
trap cleanup EXIT

psql_db() {
  docker exec -i "$PG_NAME" psql -X -q -U postgres -d "$DB" -v ON_ERROR_STOP=1 "$@"
}

dbmate_run() {
  # Run dbmate with the arguments on the migrations in $WORK_DIR/migrations.
  local ctr="dbmate-$CI_TAG" rc=0
  docker rm -f -v "$ctr" >/dev/null 2>&1 || true
  docker create --name "$ctr" --network "$NET_NAME" \
    -e DATABASE_URL="postgres://postgres:$PG_PASSWORD@pg:5432/$DB?sslmode=disable" \
    "$DBMATE_IMAGE" --no-dump-schema --migrations-dir /tmp/migrations "$@" >/dev/null
  docker cp "$WORK_DIR/migrations/." "$ctr:/tmp/migrations" >/dev/null
  docker start -a "$ctr" || rc=$?
  docker rm -f -v "$ctr" >/dev/null 2>&1 || true
  return "$rc"
}

expect_one() {
  # Fail if the SQL in $1 does not return the text "t".
  local got
  got="$(psql_db -At -c "$1")"
  [[ "$got" == "t" ]] || fail "$2 (the query returned '$got')."
  log "OK: $2"
}

log "Start $PG_NAME from $POSTGIS_IMAGE (no host port)."
docker network create "$NET_NAME" >/dev/null
docker run -d --name "$PG_NAME" --platform "${PG_PLATFORM:-linux/amd64}" --network "$NET_NAME" --network-alias pg \
  -e POSTGRES_PASSWORD="$PG_PASSWORD" "$POSTGIS_IMAGE" >/dev/null
for i in $(seq 1 120); do
  if docker exec "$PG_NAME" pg_isready -q -h 127.0.0.1 -U postgres 2>/dev/null; then
    log "The database is ready after about $i seconds."
    break
  fi
  [[ $i -eq 120 ]] && fail "The database did not start in 120 seconds."
  sleep 1
done
docker exec "$PG_NAME" psql -X -q -U postgres -d postgres -v ON_ERROR_STOP=1 -c "CREATE DATABASE $DB TEMPLATE template0;"

# Step 1: apply each migration before CH-1.
mkdir -p "$WORK_DIR/migrations"
for f in "$SCOUT_DIR"/db/migrations/*.sql; do
  [[ "$(basename "$f")" < "$CH_1_FILE" ]] && cp "$f" "$WORK_DIR/migrations/"
done
log "Apply the migrations before CH-1."
dbmate_run migrate --strict

# Step 2: write rows like a running system.
psql_db <<'SQL'
INSERT INTO auth.app_user (username, display_name, role) VALUES ('up-person', 'Up person', 'member');
INSERT INTO core.scouting_note (author_user_id, client, origin, title)
SELECT id, 'ui', 'typed', 'up typed note' FROM auth.app_user WHERE username = 'up-person';
INSERT INTO core.scouting_note (author_user_id, client, origin, title, pinned_text)
SELECT id, 'scout_chat', 'pinned_message', 'up old pin', 'Old pinned text' FROM auth.app_user WHERE username = 'up-person';
INSERT INTO ops.ai_usage (feature, model, input_tokens, cache_write_tokens, cache_read_tokens, output_tokens, cost_usd)
VALUES ('parser', 'claude-haiku-5-5', 10, 0, 0, 5, 0.001);
SQL

# Step 3: apply CH-1 on the database with rows.
cp "$SCOUT_DIR/db/migrations/$CH_1_FILE" "$WORK_DIR/migrations/"
log "Apply $CH_1_FILE on the database with rows."
dbmate_run migrate --strict

expect_one "SELECT count(*) = 2 AND bool_and(source_message_id IS NULL AND thread_id IS NULL)
              FROM core.scouting_note WHERE title LIKE 'up %'" "The migration keeps each note and sets no chat link"
expect_one "SELECT count(*) = 1 FROM ops.ai_usage WHERE message_id IS NULL" "The migration keeps the usage row"
expect_one "SELECT count(*) = 1 FROM core.chat_thread WHERE kind = 'journal'" "The journal thread exists"

# Step 4: run the CH-1 database checks on the upgraded database.
log "Run the checks in ch_1_chat.sql."
psql_db -o /dev/null <"$SCOUT_DIR/db/tests/ch_1_chat.sql" || fail "The checks in ch_1_chat.sql failed."

# Step 5: write one person message, then the down step and the up step again.
psql_db -c "INSERT INTO core.chat_message (thread_id, author_kind, author_user_id, body)
            SELECT t.id, 'person', u.id, 'up message' FROM core.chat_thread t, auth.app_user u
             WHERE t.kind = 'journal' AND u.username = 'up-person'"
log "Roll back $CH_1_FILE."
dbmate_run rollback
expect_one "SELECT to_regclass('core.chat_thread') IS NULL AND to_regclass('core.chat_message') IS NULL
            AND to_regclass('core.chat_read') IS NULL
            AND NOT EXISTS (SELECT 1 FROM information_schema.columns
                             WHERE table_schema = 'core' AND table_name = 'scouting_note'
                               AND column_name IN ('source_message_id', 'thread_id'))
            AND NOT EXISTS (SELECT 1 FROM pg_constraint
                             WHERE conname IN ('ai_usage_message_fk', 'agent_job_watch_thread_fk',
                                               'agent_job_watch_message_fk', 'agent_job_watch_same_thread_fk'))" \
  "The down step removes the CH-1 tables, columns and foreign keys"
expect_one "SELECT count(*) = 2 FROM core.scouting_note WHERE title LIKE 'up %'" "The down step keeps the notes"
log "Apply $CH_1_FILE again."
dbmate_run migrate --strict
expect_one "SELECT count(*) = 1 FROM core.chat_thread WHERE kind = 'journal'" \
  "The up step works again after the down step"

log "The CH-1 upgrade test passed."
