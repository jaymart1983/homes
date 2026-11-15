#!/usr/bin/env bash
# Test of work package P0-05: the database cutover SQL and the legacy import.
#
# The test does the database steps of scout/ops/runbooks/db-cutover.md on a temporary cluster:
#   1. Start postgis 16-3.6 with the old superuser "scout" and the old database "scout".
#   2. Load a schema copy of the old tables with fixture rows (13,132 listings).
#   3. Step 5: make the database scoutguide, run the up part of 0001 as the superuser, set role passwords.
#   4. Step 6: copy the named old tables with pg_dump and pg_restore, then run legacy_schema.sql.
#   5. Step 7: run postgis_update.sql in each database.
#   6. Step 8: run dbmate as scout_owner. Load the area seed and the other seeds.
#   7. Step 9: run import.sql, checks.sql and report.sql.
# Then it checks the known results of the hand-made fixture rows and the refusal cases.
#
# Usage:
#   scout/db/tests/p0_05_legacy_import_test.sh
#
# Environment:
#   CI_TAG      Unique suffix for the container and network names. Default: "p0-05-<process id>".
#   REPORT_OUT  Optional file path. The test writes the report of the fixture run to it.
#   KEEP_DB     Set to any value to keep the container after the test (for debugging only).
#
# The script needs Docker. It publishes no host port. It removes its containers and network at the end.
set -euo pipefail
# shellcheck source=../../ops/ci/lib.sh
source "$(dirname "$0")/../../ops/ci/lib.sh"

CI_TAG="${CI_TAG:-p0-05-$$}"
PG_NAME="pg-$CI_TAG"
NET_NAME="net-$CI_TAG"
SU=scout
SU_PASSWORD="ci-only-$RANDOM$RANDOM"
OWNER_PASSWORD="ci${RANDOM}owner${RANDOM}"
WORK_DIR="$(mktemp -d)"
FIXTURES="$SCOUT_DIR/db/tests/fixtures/legacy_v1"
ML="$SCOUT_DIR/db/migrate_legacy"
# The same table list as db-cutover.md step 6.
LEGACY_TABLES=(listings listing_snapshots campgrounds events news_items locations users roles app_settings)

cleanup() {
  if [[ -n "${KEEP_DB:-}" ]]; then
    log "KEEP_DB is set. Remove the test container yourself: docker rm -f -v $PG_NAME dbmate-$CI_TAG; docker network rm $NET_NAME"
    return 0
  fi
  docker rm -f -v "$PG_NAME" "dbmate-$CI_TAG" >/dev/null 2>&1 || true
  docker network rm "$NET_NAME" >/dev/null 2>&1 || true
  rm -rf "$WORK_DIR"
}
trap cleanup EXIT

psql_su() {
  # Run SQL as the superuser over the local socket. $1 is the database. Other arguments go to psql.
  local db="$1"
  shift
  docker exec -i "$PG_NAME" psql -X -q -U "$SU" -d "$db" -v ON_ERROR_STOP=1 "$@"
}

expect_one() {
  # Fail if the SQL in $1 does not return the text "t" in scoutguide.
  local got sql="$1"
  [[ "$sql" =~ ^[[:space:]]*SELECT ]] || sql="SELECT $sql"
  got="$(psql_su scoutguide -At -c "$sql")"
  [[ "$got" == "t" ]] || fail "$2 (the query returned '$got')."
  log "OK: $2"
}

expect_fail() {
  # Fail if the command succeeds. $1 is the description, $2 the text that the error must contain.
  local desc="$1" want="$2" out rc=0
  shift 2
  out="$("$@" 2>&1)" || rc=$?
  [[ $rc -ne 0 ]] || fail "$desc: the command succeeded, but it must fail."
  grep -qF -- "$want" <<<"$out" || { printf '%s\n' "$out" | tail -20 >&2; fail "$desc: the error does not contain '$want'."; }
  log "OK: $desc (refused as expected)."
}

# Step 1: the old cluster. ----------------------------------------------------------------------------
log "Start $PG_NAME from $POSTGIS_IMAGE with the superuser $SU (no host port)."
docker network create "$NET_NAME" >/dev/null
docker run -d --name "$PG_NAME" --platform "${PG_PLATFORM:-linux/amd64}" --network "$NET_NAME" --network-alias pg \
  -e POSTGRES_USER="$SU" -e POSTGRES_DB=scout -e POSTGRES_PASSWORD="$SU_PASSWORD" "$POSTGIS_IMAGE" >/dev/null
for i in $(seq 1 180); do
  if docker exec "$PG_NAME" pg_isready -q -h 127.0.0.1 -U "$SU" -d scout 2>/dev/null; then
    log "The database is ready after about $i seconds."
    break
  fi
  [[ $i -eq 180 ]] && fail "The database did not start in 180 seconds."
  sleep 1
done
# The image init script makes PostGIS in the database scout, like in the old stack.
psql_su scout -c "CREATE EXTENSION IF NOT EXISTS postgis;"

# Step 2: the old tables and the fixture rows. -----------------------------------------------------
log "Load the schema copy of the old tables and the fixture rows."
psql_su scout -o /dev/null <"$FIXTURES/schema.sql"
psql_su scout -o /dev/null <"$FIXTURES/rows.sql"
n="$(psql_su scout -At -c "SELECT count(*) FROM listings")"
[[ "$n" == "13132" ]] || fail "The fixture has $n listings. It must have 13132."
log "The old database has $n listings."

# Step 3 (runbook step 5): database, roles, extensions, role passwords. ----------------------------
psql_su postgres -c "CREATE DATABASE scoutguide TEMPLATE template0 ENCODING 'UTF8';"
sed '/^-- migrate:down/,$d' "$SCOUT_DIR/db/migrations/0001_p0_03_roles.sql" | psql_su scoutguide
printf "ALTER ROLE scout_owner LOGIN PASSWORD '%s';\n" "$OWNER_PASSWORD" | psql_su postgres
expect_one "SELECT rolcanlogin FROM pg_roles WHERE rolname = 'scout_owner'" "scout_owner can log in"
# The superuser password change and its check, like db-cutover.md step 5. The check connects to the
# container address, not to the loopback address, because the image trusts loopback connections.
NEW_SU_PASSWORD="ci-new-$RANDOM$RANDOM"
printf "ALTER ROLE %s LOGIN PASSWORD '%s';\n" "$SU" "$NEW_SU_PASSWORD" | psql_su postgres
su_login() {
  printf '%s\n' "$1" | docker exec -i "$PG_NAME" sh -c \
    'read -r PGPASSWORD; export PGPASSWORD; psql -X -h "$(hostname -i | cut -d" " -f1)" -U scout -d postgres -Atc "select 1"'
}
expect_fail "the old superuser password" "password authentication failed" su_login "$SU_PASSWORD"
[[ "$(su_login "$NEW_SU_PASSWORD")" == "1" ]] || fail "The new superuser password does not work."
log "OK: the new superuser password works."

# Step 4 (runbook step 6): copy the named old tables into legacy. ----------------------------------
t_args=()
for t in "${LEGACY_TABLES[@]}"; do t_args+=(-t "public.$t"); done
log "Copy the old tables with pg_dump and pg_restore."
docker exec "$PG_NAME" sh -c "pg_dump -U $SU -d scout -Fc --no-owner --no-privileges ${t_args[*]} \
  | pg_restore -U $SU -d scoutguide --no-owner --no-privileges --exit-on-error"
psql_su scoutguide <"$ML/legacy_schema.sql"
expect_one "SELECT to_regclass('legacy.secrets') IS NULL AND to_regclass('public.secrets') IS NULL
              AND to_regclass('legacy.api_tokens') IS NULL AND to_regclass('legacy.itineraries') IS NULL" \
  "secrets, api_tokens and archived tables do not enter scoutguide"
expect_fail "legacy_schema.sql runs a second time" "This step ran before" \
  psql_su scoutguide -f - <"$ML/legacy_schema.sql"

# Step 5 (runbook step 7): PostGIS update in each database. ----------------------------------------
for db in $(psql_su postgres -At -c "SELECT datname FROM pg_database WHERE datallowconn ORDER BY 1"); do
  log "PostGIS update in $db."
  psql_su "$db" <"$ML/postgis_update.sql"
done

# Step 6 (runbook step 8): dbmate as scout_owner, then the area seed. ------------------------------
mkdir -p "$WORK_DIR/migrations"
cp "$SCOUT_DIR"/db/migrations/*.sql "$WORK_DIR/migrations/"
log "Run dbmate with the scout_owner credential."
docker create --name "dbmate-$CI_TAG" --network "$NET_NAME" \
  -e DATABASE_URL="postgres://scout_owner:$OWNER_PASSWORD@pg:5432/scoutguide?sslmode=disable" \
  "$DBMATE_IMAGE" --no-dump-schema --migrations-dir /tmp/migrations migrate --strict >/dev/null
docker cp "$WORK_DIR/migrations/." "dbmate-$CI_TAG:/tmp/migrations" >/dev/null
docker start -a "dbmate-$CI_TAG" >/dev/null
docker rm -f -v "dbmate-$CI_TAG" >/dev/null
# Load each seed in name order, as migrations.sh does: areas.sql, then search_parts.sql.
# The checks in scout/db/tests/ at the end need each seed. scout/ops/runbooks/search-parts.md loads search_parts.sql.
for s in "$SCOUT_DIR"/db/seeds/*.sql; do
  log "Load the seed $(basename "$s")."
  psql_su scoutguide -o /dev/null <"$s" || fail "The seed $(basename "$s") failed."
done

# Step 7 (runbook step 9): import. ------------------------------------------------------------------
docker cp "$ML" "$PG_NAME:/tmp/migrate_legacy" >/dev/null
expect_fail "import.sql with a wrong expected listing count" "The expected count is 13131" \
  psql_su scoutguide -v expected_listings=13131 -f /tmp/migrate_legacy/import.sql
expect_one "SELECT count(*) = 0 FROM core.listing" "the refused import changed nothing"

log "Run import.sql."
start=$SECONDS
psql_su scoutguide -v expected_listings=13132 -v expected_users=2 -f /tmp/migrate_legacy/import.sql \
  >"$WORK_DIR/import.out" 2>&1 || { cat "$WORK_DIR/import.out" >&2; fail "import.sql failed."; }
log "import.sql passed in $((SECONDS - start)) seconds. Its output:"
sed 's/^/  | /' "$WORK_DIR/import.out"

log "Run checks.sql alone after the import."
psql_su scoutguide -f /tmp/migrate_legacy/checks.sql >"$WORK_DIR/checks.out" 2>&1 ||
  { cat "$WORK_DIR/checks.out" >&2; fail "checks.sql failed after the import."; }

psql_su scoutguide -At -f /tmp/migrate_legacy/report.sql >"$WORK_DIR/report.md"
grep -q '^# Legacy import report' "$WORK_DIR/report.md" || fail "report.sql wrote no report."
if grep -Eqi 'zillowstatic|rdcpix|cdn-redfin|@example\.org|\$argon2' "$WORK_DIR/report.md"; then
  fail "The report holds a portal image URL, an e-mail address or a password hash."
fi
[[ -n "${REPORT_OUT:-}" ]] && cp "$WORK_DIR/report.md" "$REPORT_OUT"
log "report.sql wrote $(wc -l <"$WORK_DIR/report.md") lines."

# Known results of the hand-made rows. --------------------------------------------------------------
act() { echo "(SELECT action || ':' || reason FROM legacy.import_log WHERE old_table = '$1' AND old_id = '$2')"; }
expect_one "$(act listings redfin:1001) = 'moved:in_ada_county_and_price_band'" "redfin:1001 moves"
expect_one "SELECT l.list_price = 450000 AND l.status = 'unknown' AND l.in_band AND l.price_known
              AND l.year_built = 1998 AND l.lot_sqft = 7405 AND l.hoa_fee_monthly = 45
              AND l.list_date = '2026-09-01' AND l.property_type = 'single_family'
              AND l.city = 'Boise' AND l.state = 'ID' AND l.postal_code = '83702' AND l.unit IS NULL
              AND l.address_key = '123 w main st||83702' AND l.listing_agent = 'Pat Agent'
              AND l.status_detail = 'Old status: active' AND l.photo_count = 1
              AND a.slug = 'id-boise' AND s.slug = 'legacy-redfin' AND l.created_by = 'migration:legacy'
              FROM core.listing l JOIN core.area a ON a.id = l.city_area_id JOIN core.source s ON s.id = l.source_id
             WHERE l.id = (SELECT new_id FROM legacy.import_log WHERE old_id = 'redfin:1001')" \
  "redfin:1001 has the parsed values"
expect_one "SELECT x.external_id = '1001' AND x.portal_path = '/ID/Boise/123-W-Main-St-83702/home/1001'
              FROM core.listing_external_id x
             WHERE x.listing_id = (SELECT new_id FROM legacy.import_log WHERE old_id = 'redfin:1001')" \
  "redfin:1001 has the Redfin external id and the portal path"
expect_one "SELECT count(*) = 1 AND bool_and(seq = 0 AND url_medium = 'https://ssl.cdn-redfin.com/photo/92/bigphoto/123/1001_0.jpg')
              FROM core.listing_photo WHERE listing_id = (SELECT new_id FROM legacy.import_log WHERE old_id = 'redfin:1001')" \
  "redfin:1001 has its Redfin thumbnail as photo seq 0"
expect_one "SELECT string_agg(kind || ':' || coalesce(price::text, '-') || ':' || coalesce(status, '-'), ',' ORDER BY at, kind)
              = 'listed:450000:active,price_change:440000:active,status_change:440000:pending,price_change:430000:sold,status_change:430000:sold'
              FROM core.listing_event WHERE listing_id = (SELECT new_id FROM legacy.import_log WHERE old_id = 'redfin:1001')" \
  "redfin:1001 gets 5 change events from 5 snapshots"
expect_one "SELECT payload::text NOT ILIKE '%zillowstatic%' AND payload::text NOT ILIKE '%cdn-redfin%'
              AND payload::text LIKE '%[portal image URL removed]%' AND external_id = 'redfin:1002'
              AND payload #>> '{details,listing_url}' = 'https://www.redfin.com/ID/Boise/200-N-8th-St-83702/home/1002'
              AND payload #> '{details,photos}' = '[\"[portal image URL removed]\", \"[portal image URL removed]\"]'::jsonb
              AND payload ->> 'thumbnail_url' = '[portal image URL removed]'
              FROM raw.record WHERE entity_type = 'listing'
               AND entity_id = (SELECT new_id FROM legacy.import_log WHERE old_id = 'redfin:1002')" \
  "redfin:1002 raw record keeps the old row without portal image URLs"
expect_one "SELECT NOT price_known AND list_price IS NULL AND in_band AND photo_count = 0 FROM core.listing
             WHERE id IN (SELECT new_id FROM legacy.import_log WHERE old_id IN ('redfin:1002', 'redfin:1003'))
             GROUP BY 1 HAVING count(*) = 2" \
  "a null price and a price of 0 give price_known = false"
expect_one "$(act listings redfin:1004) = 'moved:in_ada_county_and_price_band' AND $(act listings redfin:1005) = 'moved:in_ada_county_and_price_band'" \
  "the band limits 225,000 and 1,200,000 USD move"
expect_one "$(act listings redfin:1006) = 'archived:price_outside_band' AND $(act listings redfin:1007) = 'archived:price_outside_band'" \
  "prices just outside the band are archived"
expect_one "$(act listings redfin:1008) = 'archived:outside_ada_county' AND $(act listings redfin:1014) = 'archived:outside_ada_county'" \
  "rows in Canyon County and in Utah are archived"
expect_one "$(act listings redfin:1009) = 'archived:reject:no_point' AND $(act listings redfin:abc) = 'archived:reject:unknown_id_format'
              AND $(act listings redfin:1010) = 'archived:reject:no_street_address' AND $(act listings unknown:1) = 'archived:reject:unknown_id_format'" \
  "bad old rows are rejected with a reason"
expect_one "SELECT NOT EXISTS (SELECT 1 FROM core.listing_external_id WHERE listing_id = i.new_id)
              AND NOT EXISTS (SELECT 1 FROM core.listing_photo WHERE listing_id = i.new_id)
              AND (SELECT s.slug FROM core.listing l JOIN core.source s ON s.id = l.source_id WHERE l.id = i.new_id) = 'legacy-zillow'
              FROM legacy.import_log i WHERE i.old_id = 'zillow:2001'" \
  "zillow:2001 keeps its facts with no photo and no external id"
expect_one "SELECT string_agg(field, ',' ORDER BY field) = 'baths,beds,hoa,list_date,lot_sqft,sqft,year_built'
              FROM legacy.import_field_reject WHERE old_id = 'redfin:1011'" \
  "redfin:1011 bad values become field rejects"
expect_one "SELECT l.beds IS NULL AND l.baths IS NULL AND l.year_built IS NULL AND l.property_type = 'condo'
              FROM core.listing l WHERE l.id = (SELECT new_id FROM legacy.import_log WHERE old_id = 'redfin:1011')" \
  "redfin:1011 moves with NULL for the bad values"
expect_one "SELECT l.unit = '12' AND l.address_line = '456 Oak Ave #12' AND l.address_key = '456 oak ave|12|83642'
              AND l.hoa_fee_monthly = 100 AND l.property_type = 'townhouse' AND a.slug = 'id-meridian'
              FROM core.listing l JOIN core.area a ON a.id = l.city_area_id
             WHERE l.id = (SELECT new_id FROM legacy.import_log WHERE old_id = 'redfin:1012')" \
  "redfin:1012 gets the unit, the yearly HOA as a monthly value and the city Meridian"
expect_one "SELECT count(*) > 1000
              AND bool_and(l.city = 'Boise' AND l.state = 'ID' AND l.postal_code = '83702' AND l.unit IS NULL
                           AND l.address_line ~ '^[0-9]+ N Test St\$'
                           AND l.address_key = lower(l.address_line) || '||83702')
              AND count(*) FILTER (WHERE i.old_id LIKE 'zillow:%') > 0
              AND count(*) FILTER (WHERE i.old_id LIKE 'redfin:%') > 0
              FROM legacy.import_log i JOIN core.listing l ON l.id = i.new_id
             WHERE i.old_id ~ '^(redfin:1[0-9]{5}|zillow:9[0-9]{5})\$'" \
  "the generated rows parse in the 4-part Redfin form and the 3-part Zillow form"
expect_one "SELECT url_medium = 'https://ssl.cdn-redfin.com/photo/92/bigphoto/130/1013_0.jpg' FROM core.listing_photo
             WHERE listing_id = (SELECT new_id FROM legacy.import_log WHERE old_id = 'redfin:1013')" \
  "an http Redfin thumbnail becomes an https photo URL"
expect_one "SELECT l.hoa_fee_monthly = 100 AND l.photo_count = 0 AND i.detail ->> 'photo' = 'dropped'
              FROM legacy.import_log i JOIN core.listing l ON l.id = i.new_id WHERE i.old_id = 'redfin:1015'" \
  "redfin:1015 gets a quarterly HOA as a monthly value, and its realtor.com thumbnail is dropped"

expect_one "$(act campgrounds osm:node/1) = 'moved:utah_within_100_miles' AND $(act campgrounds osm:node/7) = 'moved:utah_within_100_miles'
              AND $(act campgrounds idaho:lucky-peak) = 'moved:ada_county'
              AND $(act campgrounds 232) = 'archived:utah_farther_than_100_miles'
              AND $(act campgrounds osm:node/3) = 'archived:outside_utah_and_ada_county'
              AND $(act campgrounds osm:node/4) = 'archived:outside_utah_and_ada_county'
              AND $(act campgrounds osm:node/6) = 'archived:outside_utah_and_ada_county'
              AND $(act campgrounds osm:node/8) = 'archived:reject:no_point'" \
  "campgrounds follow the 100-mile rule and the Ada County rule"
expect_one "SELECT p.state = 'UT' AND p.website = 'https://example.org/camp' AND p.tags = '{\"operator\": \"State\", \"addr:city\": \"Park City\"}'::jsonb
              AND p.category = 'campground' AND s.slug = 'legacy-osm'
              FROM core.place p JOIN core.source s ON s.id = p.source_id
             WHERE p.id = (SELECT new_id FROM legacy.import_log WHERE old_table = 'campgrounds' AND old_id = 'osm:node/1')" \
  "a moved campground keeps its tags without the derived values"
expect_one "SELECT p.name = 'Campground (unnamed)' FROM core.place p
             WHERE p.id = (SELECT new_id FROM legacy.import_log WHERE old_table = 'campgrounds' AND old_id = 'osm:node/7')" \
  "a campground with no name gets a default name"
expect_one "SELECT p.tags = '{}'::jsonb AND s.slug = 'legacy-other' FROM core.place p JOIN core.source s ON s.id = p.source_id
             WHERE p.id = (SELECT new_id FROM legacy.import_log WHERE old_table = 'campgrounds' AND old_id = 'idaho:lucky-peak')" \
  "a campground drops its preview image URL"

expect_one "$(act events evt:a) LIKE 'moved:%' AND $(act events evt:c) LIKE 'moved:%' AND $(act events evt:f) LIKE 'moved:%'
              AND $(act events evt:h) LIKE 'moved:%' AND $(act events evt:b) = 'archived:past_event'
              AND $(act events evt:d) = 'archived:outside_ada_county' AND $(act events evt:e) = 'archived:reject:no_point'
              AND $(act events evt:g) = 'archived:reject:no_start_time'" \
  "events: future events in Ada County move"
expect_one "SELECT e.category = 'music' AND e.image_url = 'https://example.org/a.jpg' AND e.description = 'Music in the park'
              FROM core.event e WHERE e.id = (SELECT new_id FROM legacy.import_log WHERE old_table = 'events' AND old_id = 'evt:a')" \
  "evt:a gets its category, image and description"
expect_one "SELECT e.image_url IS NULL AND e.category = 'theatre' FROM core.event e
             WHERE e.id = (SELECT new_id FROM legacy.import_log WHERE old_table = 'events' AND old_id = 'evt:f')" \
  "evt:f drops its portal image URL"
expect_one "SELECT e.ends_at IS NULL AND e.url IS NULL FROM core.event e
             WHERE e.id = (SELECT new_id FROM legacy.import_log WHERE old_table = 'events' AND old_id = 'evt:h')" \
  "evt:h drops an end time before the start and a bad URL"

expect_one "$(act news_items 1) LIKE 'moved:%' AND $(act news_items 5) LIKE 'moved:%' AND $(act news_items 7) LIKE 'moved:%'
              AND $(act news_items 2) = 'archived:older_than_90_days' AND $(act news_items 3) = 'archived:location_outside_ada_county'
              AND $(act news_items 4) = 'archived:no_location' AND $(act news_items 6) = 'archived:reject:bad_url'
              AND $(act news_items 8) = 'archived:reject:duplicate_url'" \
  "news: Boise-area rows of the last 90 days move"
expect_one "SELECT n.image_url IS NULL AND n.region = 'boise' FROM core.news_item n
             WHERE n.id = (SELECT new_id FROM legacy.import_log WHERE old_table = 'news_items' AND old_id = '7')" \
  "news 7 drops its portal image URL"

expect_one "SELECT string_agg(username || ':' || role || ':' || (pw_hash IS NOT NULL)::text || ':' || (totp_secret_enc IS NULL)::text, ',' ORDER BY username)
              = 'owner.person:admin:true:true,partner:member:false:true' FROM auth.app_user" \
  "users: is_admin gives admin, the other user is member, TOTP is not moved, a non-Argon2 hash is dropped"
expect_one "SELECT pw_hash LIKE '\$argon2id\$%' FROM auth.app_user WHERE username = 'owner.person'" \
  "the Argon2 password hash moves unchanged"
expect_one "SELECT NOT EXISTS (SELECT 1 FROM raw.record WHERE payload::text ILIKE '%@example.org%' OR payload::text ILIKE '%argon2%')" \
  "no raw record holds an e-mail address or a password hash"
expect_one "SELECT count(*) = 0 FROM ops.setting WHERE updated_by = 'migration:legacy'
              AND (SELECT count(*) FROM legacy.import_log WHERE old_table = 'app_settings' AND action = 'archived') = 2" \
  "old settings are archived, because the new app uses no old key"
expect_one "SELECT outcome = 'ok' AND complete_pull AND finished_at IS NOT NULL AND records_seen > 13132
              FROM jobs.run WHERE kind = 'import' AND requested_by = 'migration:legacy'" \
  "the job run of the import is closed"

# Access and refusal cases. ------------------------------------------------------------------------
for r in scout_app scout_worker scout_explorer scout_readonly; do
  expect_fail "role $r reads legacy.listings" "permission denied" \
    psql_su scoutguide -c "SET ROLE $r; SELECT count(*) FROM legacy.listings;"
done
expect_fail "scout_explorer reads auth.app_user" "permission denied" \
  psql_su scoutguide -c "SET ROLE scout_explorer; SELECT count(*) FROM auth.app_user;"
expect_fail "import.sql runs a second time" "The legacy import ran before" \
  psql_su scoutguide -f /tmp/migrate_legacy/import.sql
expect_fail "checks.sql finds a zillowstatic.com URL in a served table" "no_zillowstatic_url_in_served_tables" \
  psql_su scoutguide -c "BEGIN;" \
    -c "UPDATE core.place SET tags = tags || '{\"img\": \"https://photos.zillowstatic.com/x.jpg\"}' WHERE id = (SELECT min(id) FROM core.place);" \
    -f /tmp/migrate_legacy/checks.sql
expect_fail "checks.sql finds a moved row outside Ada County" "listings_inside_ada_county" \
  psql_su scoutguide -c "BEGIN;" \
    -c "UPDATE core.listing SET geom = 'SRID=4326;POINT(-111.89 40.76)' WHERE id = (SELECT min(new_id) FROM legacy.import_log WHERE old_table = 'listings' AND action = 'moved');" \
    -f /tmp/migrate_legacy/checks.sql
expect_fail "checks.sql finds a moved price outside the band" "listings_no_known_price_outside_band" \
  psql_su scoutguide -c "BEGIN;" \
    -c "ALTER TABLE core.listing DROP CONSTRAINT listing_in_band_needs_price; UPDATE core.listing SET list_price = 1500000 WHERE id = (SELECT min(new_id) FROM legacy.import_log WHERE old_table = 'listings' AND action = 'moved');" \
    -f /tmp/migrate_legacy/checks.sql
log "Run checks.sql again after the refusal cases. Nothing must have changed."
psql_su scoutguide -f /tmp/migrate_legacy/checks.sql >/dev/null 2>&1 || fail "checks.sql fails after the refusal cases."

# The migration rule of PLAN.md section 4.1 must still hold. The schema legacy is outside its scope.
for t in "$SCOUT_DIR"/db/tests/*.sql; do
  log "Run the checks in $(basename "$t") on the imported database."
  psql_su scoutguide -o /dev/null <"$t" || fail "The checks in $(basename "$t") failed after the import."
done

log "Summary of the fixture run:"
sed -n '/^## 1\./,/^## 2\./p' "$WORK_DIR/report.md" | sed 's/^/  | /'
log "The P0-05 legacy import test passed."
