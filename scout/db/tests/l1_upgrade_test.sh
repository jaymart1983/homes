#!/usr/bin/env bash
# Upgrade test of work package L1 (subsystem-listings.md work package L1).
# The test applies the L1 migration to a database that already has the P0-03 migrations and rows.
# This is the "copy of the migrated database" case. The test also runs the down step and the up step again.
#
# Usage:
#   scout/db/tests/l1_upgrade_test.sh
#
# Environment:
#   CI_TAG  Unique suffix for the container and network names. Default: "l1-<process id>".
#
# The script needs Docker. It publishes no host port. It removes its container and network at the end.
set -euo pipefail
# shellcheck source=../../ops/ci/lib.sh
source "$(dirname "$0")/../../ops/ci/lib.sh"

CI_TAG="${CI_TAG:-l1-$$}"
PG_NAME="pg-$CI_TAG"
NET_NAME="net-$CI_TAG"
PG_PASSWORD="ci-only-$RANDOM$RANDOM"
WORK_DIR="$(mktemp -d)"
L1_FILE="0012_l1_listing_photo_detail.sql"
DB=scoutguide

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

# Step 1: apply each migration before L1.
mkdir -p "$WORK_DIR/migrations"
for f in "$SCOUT_DIR"/db/migrations/*.sql; do
  [[ "$(basename "$f")" < "$L1_FILE" ]] && cp "$f" "$WORK_DIR/migrations/"
done
log "Apply the migrations before L1."
dbmate_run migrate --strict

# Step 2: write rows like the legacy import. Prices: in the band, over the band, under the band and no price.
psql_db <<'SQL'
INSERT INTO core.listing (address_line, address_key, geom, status, list_price, source_id, created_by, updated_by)
SELECT 'row ' || p.n, 'row ' || p.n || '|83702', 'SRID=4326;POINT(-116.2 43.6)', 'unknown', p.price,
       (SELECT id FROM core.source WHERE slug = 'legacy-redfin'), 'migration:legacy', 'migration:legacy'
FROM (VALUES (1, 500000), (2, 1500000), (3, 100000), (4, NULL), (5, 225000), (6, 1200000)) AS p(n, price);
SQL

# Step 3: apply L1 on the database with rows.
cp "$SCOUT_DIR/db/migrations/$L1_FILE" "$WORK_DIR/migrations/"
log "Apply $L1_FILE on the database with rows."
dbmate_run migrate --strict

expect_one "SELECT count(*) = 6 FROM core.listing" "The migration keeps each row"
expect_one "SELECT bool_and(in_band = (n IN (1, 4, 5, 6))) FROM (SELECT substr(address_line, 5)::int AS n, in_band FROM core.listing) s" \
  "Existing rows get in_band from the band rule (225,000 to 1,200,000 USD, or no price)"
expect_one "SELECT bool_and(price_known = (list_price IS NOT NULL)) FROM core.listing" "Existing rows get price_known"
expect_one "SELECT bool_and(detail_state = 'none' AND photo_count = 0 AND NOT is_builder_plan) FROM core.listing" \
  "Existing rows get the column defaults"

# Step 4: load the seed files like migrations.sh. Some checks need the seed rows.
for s in "$SCOUT_DIR"/db/seeds/*.sql; do
  [[ -e "$s" ]] || continue
  log "Load the seed $(basename "$s")."
  psql_db -o /dev/null <"$s" || fail "The seed $(basename "$s") failed."
done
# Then run each database check on the upgraded database.
for t in "$SCOUT_DIR"/db/tests/*.sql; do
  [[ -e "$t" ]] || continue
  log "Run the checks in $(basename "$t")."
  psql_db -o /dev/null <"$t" || fail "The checks in $(basename "$t") failed."
done

# Step 5: the down step, then the up step again.
psql_db -c "UPDATE core.listing SET status = 'coming_soon' WHERE address_line = 'row 1'"
log "Roll back $L1_FILE."
dbmate_run rollback
expect_one "SELECT to_regclass('core.listing_photo') IS NULL AND NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'core' AND table_name = 'listing' AND column_name = 'in_band')" \
  "The down step removes the L1 tables and columns"
expect_one "SELECT status = 'unknown' FROM core.listing WHERE address_line = 'row 1'" \
  "The down step changes coming_soon to unknown"
log "Apply $L1_FILE again."
dbmate_run migrate --strict
expect_one "SELECT count(*) = 6 FROM core.listing WHERE price_known = (list_price IS NOT NULL)" \
  "The up step works again after the down step"

log "The L1 upgrade test passed."
