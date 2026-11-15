#!/usr/bin/env bash
# Upgrade test of work package AG-1 (subsystem-ai-agents.md section 12, check "applies on a migrated copy").
# The test applies each migration before AG-1, writes rows, and then applies the first AG-1 migration (0810).
# It checks that the foreign key migration (0811) refuses an orphan agent row. Then it applies 0811.
# Then it runs scout/db/tests/ag_1_checks.sql, the down steps and the up steps again.
#
# Usage:
#   scout/db/tests/ag_1_upgrade_test.sh
#
# Environment:
#   CI_TAG  Unique suffix for the container and network names. Default: "ag-1-<process id>".
#
# The script needs Docker. It publishes no host port. It removes its container and network at the end.
set -euo pipefail
# shellcheck source=../../ops/ci/lib.sh
source "$(dirname "$0")/../../ops/ci/lib.sh"

CI_TAG="${CI_TAG:-ag-1-$$}"
PG_NAME="pg-$CI_TAG"
NET_NAME="net-$CI_TAG"
PG_PASSWORD="ci-only-$RANDOM$RANDOM"
WORK_DIR="$(mktemp -d)"
DB=scoutguide

AG_1_FILES=()
while IFS= read -r f; do AG_1_FILES+=("$f"); done < <(cd "$SCOUT_DIR/db/migrations" && ls -- *_ag_1_*.sql)
[[ ${#AG_1_FILES[@]} -eq 2 ]] || fail "AG-1 must have two migration files in scout/db/migrations."
AG_1_FILE="${AG_1_FILES[0]}"
AG_1_FK_FILE="${AG_1_FILES[1]}"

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
# Use template0 like migrations.sh. The image template has extra PostGIS extensions.
docker exec "$PG_NAME" psql -X -q -U postgres -d postgres -v ON_ERROR_STOP=1 -c "CREATE DATABASE $DB TEMPLATE template0;"

# Step 1: apply each migration before AG-1.
mkdir -p "$WORK_DIR/migrations"
for f in "$SCOUT_DIR"/db/migrations/*.sql; do
  [[ "$(basename "$f")" < "$AG_1_FILE" ]] && cp "$f" "$WORK_DIR/migrations/"
done
log "Apply the migrations before AG-1."
dbmate_run migrate --strict

# Step 2: write rows like a running system: listings, photos and a person with a favorite.
psql_db <<'SQL'
INSERT INTO core.listing (address_line, address_key, geom, status, list_price, source_id, created_by, updated_by)
SELECT 'up row ' || n, 'up row ' || n || '|84101', 'SRID=4326;POINT(-111.9 40.7)', 'active', 400000 + n,
       (SELECT id FROM core.source WHERE slug = 'legacy-redfin'), 'migration:legacy', 'migration:legacy'
FROM generate_series(1, 4) AS n;
INSERT INTO core.listing_photo (listing_id, seq, url_medium, source_id, created_by, updated_by)
SELECT l.id, 0, 'https://ssl.cdn-redfin.com/photo/92/mbphoto/291/genMid.2196291_0.jpg',
       (SELECT id FROM core.source WHERE slug = 'legacy-redfin'), 'migration:legacy', 'migration:legacy'
FROM core.listing l WHERE l.address_line LIKE 'up row %';
INSERT INTO auth.app_user (username, display_name, role) VALUES ('up-person', 'Up person', 'member');
INSERT INTO core.saved_search (user_id, name, filters, created_via)
SELECT id, 'up search', '{}', 'ui' FROM auth.app_user WHERE username = 'up-person';
SQL

# Step 3: apply AG-1 on the database with rows.
cp "$SCOUT_DIR/db/migrations/$AG_1_FILE" "$WORK_DIR/migrations/"
log "Apply $AG_1_FILE on the database with rows."
dbmate_run migrate --strict

expect_one "SELECT count(*) = 4 FROM core.listing WHERE address_line LIKE 'up row %'" "The migration keeps each listing row"
expect_one "SELECT count(*) = 4 AND bool_and(photo_key IS NULL AND room_tag IS NULL) FROM core.listing_photo" \
  "Existing photo rows keep their data and get null photo_key and room_tag"
expect_one "SELECT value = 'true'::jsonb FROM ops.setting WHERE key = 'agents.paused'" "The agents are paused after install"

# Step 3b: an orphan agent row stops the foreign key migration. Without the orphan, the migration applies.
psql_db <<'SQL'
INSERT INTO core.candidate (listing_id, saved_search_id, score, first_reviewed_at, last_reviewed_at)
SELECT min(id), (SELECT max(id) + 1000 FROM core.saved_search), 1, now(), now() FROM core.listing;
INSERT INTO core.candidate (listing_id, saved_search_id, score, first_reviewed_at, last_reviewed_at)
SELECT max(l.id), s.id, 2, now(), now() FROM core.listing l, core.saved_search s WHERE s.name = 'up search' GROUP BY s.id;
SQL
cp "$SCOUT_DIR/db/migrations/$AG_1_FK_FILE" "$WORK_DIR/migrations/"
log "Apply $AG_1_FK_FILE with one orphan candidate. The migration must fail."
if dbmate_run migrate --strict; then
  fail "$AG_1_FK_FILE applied with an orphan candidate."
fi
log "OK: $AG_1_FK_FILE refuses an orphan candidate"
# The superuser deletes the orphan. No app role can delete a candidate.
psql_db -c "DELETE FROM core.candidate WHERE saved_search_id NOT IN (SELECT id FROM core.saved_search)"
log "Apply $AG_1_FK_FILE without the orphan."
dbmate_run migrate --strict
expect_one "SELECT count(*) = 1 FROM core.candidate" "The foreign key migration keeps the valid candidate"
expect_one "SELECT count(*) = 3 FROM pg_constraint WHERE contype = 'f' AND confrelid = 'core.saved_search'::regclass
            AND conrelid IN ('core.photo_criterion'::regclass, 'core.screen_item'::regclass, 'core.candidate'::regclass)" \
  "The foreign key migration adds three keys to core.saved_search"
psql_db -c "DELETE FROM core.candidate"

# Step 4: run the AG-1 database checks on the upgraded database.
log "Run the checks in ag_1_checks.sql."
psql_db -o /dev/null <"$SCOUT_DIR/db/tests/ag_1_checks.sql" || fail "The checks in ag_1_checks.sql failed."

# Step 5: write one agent job, then the down step and the up step again.
psql_db -c "INSERT INTO jobs.agent_job (kind, listing_id, requested_by) SELECT 'favorite_research', min(id), 'user:1' FROM core.listing"
log "Roll back $AG_1_FK_FILE."
dbmate_run rollback
expect_one "SELECT NOT EXISTS (SELECT 1 FROM pg_constraint WHERE contype = 'f' AND confrelid = 'core.saved_search'::regclass
            AND conrelid = 'core.candidate'::regclass)" "The down step of $AG_1_FK_FILE removes the foreign keys"
log "Roll back $AG_1_FILE."
dbmate_run rollback
expect_one "SELECT to_regclass('jobs.agent_job') IS NULL AND to_regclass('core.finding_feedback') IS NULL
            AND NOT EXISTS (SELECT 1 FROM information_schema.columns
                             WHERE table_schema = 'core' AND table_name = 'listing_photo' AND column_name = 'photo_key')
            AND NOT EXISTS (SELECT 1 FROM ops.setting WHERE key = 'agents.paused')" \
  "The down step removes the AG-1 tables, columns and setting"
expect_one "SELECT count(*) = 4 FROM core.listing_photo" "The down step keeps the photo rows"
log "Apply $AG_1_FILE and $AG_1_FK_FILE again."
dbmate_run migrate --strict
expect_one "SELECT to_regclass('jobs.agent_job') IS NOT NULL AND to_regclass('core.finding_feedback') IS NOT NULL" \
  "The up step works again after the down step"
expect_one "SELECT count(*) = 3 FROM pg_constraint WHERE contype = 'f' AND confrelid = 'core.saved_search'::regclass
            AND conrelid IN ('core.photo_criterion'::regclass, 'core.screen_item'::regclass, 'core.candidate'::regclass)" \
  "The foreign keys exist again after the down step and the up step"

log "The AG-1 upgrade test passed."
