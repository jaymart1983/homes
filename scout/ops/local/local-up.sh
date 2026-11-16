#!/usr/bin/env bash
# Start a local Scout copy on this Mac: the database with the old data, the legacy import and the app.
# The app listens on http://localhost:55480. Run with --app-only to rebuild and restart only the app.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../../.." && pwd)"
SCOUT_DIR=$REPO/scout
source "$SCOUT_DIR/ops/ci/lib.sh"
DUMP="${SCOUT_V1_DUMP:-$REPO/backups/scout-v1-2026-11-14.dump}"
STATE=$HOME/.scout-local
NET=scout-local
PG=pg-scout-local
APP=scout-app-local
ML=$SCOUT_DIR/db/migrate_legacy
LEGACY_TABLES=(listings listing_snapshots campgrounds events news_items locations users roles app_settings)

mkdir -p "$STATE" && chmod 700 "$STATE"
rnd() { openssl rand -hex 16; }
[[ -f $STATE/secrets.env ]] || {
  {
    echo "SU_PW=$(rnd)"; echo "OWNER_PW=$(rnd)"; echo "APP_PW=$(rnd)"
    echo "EXPLORER_PW=$(rnd)"; echo "READONLY_PW=$(rnd)"
    echo "SESSION_KEY=$(openssl rand -base64 32)"; echo "STORE_KEY=$(openssl rand -base64 32)"
  } >"$STATE/secrets.env"
  chmod 600 "$STATE/secrets.env"
}
source "$STATE/secrets.env"
# An older secrets.env has no AI key store key. Add one.
if [[ -z ${AI_KEY:-} ]]; then
  AI_KEY="$(openssl rand -base64 32)"
  echo "AI_KEY=$AI_KEY" >>"$STATE/secrets.env"
fi
APP_ONLY=${1:-}

psql_su() { local db=$1; shift; docker exec -i "$PG" psql -X -q -U scout -d "$db" -v ON_ERROR_STOP=1 "$@"; }

docker rm -f "$APP" >/dev/null 2>&1 || true
if [[ "$APP_ONLY" != "--app-only" ]]; then
docker rm -f "$PG" dbmate-scout-local >/dev/null 2>&1 || true
docker network rm "$NET" >/dev/null 2>&1 || true
docker network create "$NET" >/dev/null

log "Start the database."
docker run -d --name "$PG" --platform linux/amd64 --network "$NET" --network-alias db \
  -p 127.0.0.1:55490:5432 -e POSTGRES_USER=scout -e POSTGRES_DB=scout -e POSTGRES_PASSWORD="$SU_PW" \
  "$POSTGIS_IMAGE" >/dev/null
for i in $(seq 1 180); do
  docker exec "$PG" pg_isready -q -h 127.0.0.1 -U scout -d scout 2>/dev/null && break
  [[ $i -eq 180 ]] && fail "The database did not start."
  sleep 1
done
sleep 3

log "Restore the old database dump into the database scout."
docker cp "$DUMP" "$PG:/tmp/v1.dump"
docker exec "$PG" pg_restore -U scout -d scout --no-owner --no-privileges /tmp/v1.dump 2>"$STATE/restore.err" || true
n_listings=$(psql_su scout -At -c "SELECT count(*) FROM listings")
n_users=$(psql_su scout -At -c "SELECT count(*) FROM users")
log "The old data has $n_listings listings and $n_users users."

psql_su postgres -c "CREATE DATABASE scoutguide TEMPLATE template0 ENCODING 'UTF8';"
sed '/^-- migrate:down/,$d' "$SCOUT_DIR/db/migrations/0001_p0_03_roles.sql" | psql_su scoutguide
printf "ALTER ROLE scout_owner LOGIN PASSWORD '%s';\n" "$OWNER_PW" | psql_su postgres

t_args=(); for t in "${LEGACY_TABLES[@]}"; do t_args+=(-t "public.$t"); done
docker exec "$PG" sh -c "pg_dump -U scout -d scout -Fc --no-owner --no-privileges ${t_args[*]} \
  | pg_restore -U scout -d scoutguide --no-owner --no-privileges --exit-on-error"
psql_su scoutguide <"$ML/legacy_schema.sql"
for db in $(psql_su postgres -At -c "SELECT datname FROM pg_database WHERE datallowconn ORDER BY 1"); do
  psql_su "$db" <"$ML/postgis_update.sql"
done

log "Apply the migrations as scout_owner."
docker create --name dbmate-scout-local --network "$NET" \
  -e DATABASE_URL="postgres://scout_owner:$OWNER_PW@db:5432/scoutguide?sslmode=disable" \
  "$DBMATE_IMAGE" --no-dump-schema --migrations-dir /tmp/migrations migrate --strict >/dev/null
docker cp "$SCOUT_DIR/db/migrations/." dbmate-scout-local:/tmp/migrations >/dev/null
docker start -a dbmate-scout-local
docker rm -f dbmate-scout-local >/dev/null
psql_su scoutguide -o /dev/null <"$SCOUT_DIR/db/seeds/areas.sql"

log "Run the legacy import."
docker cp "$ML" "$PG:/tmp/migrate_legacy" >/dev/null
psql_su scoutguide -v expected_listings="$n_listings" -v expected_users="$n_users" \
  -f /tmp/migrate_legacy/import.sql >"$STATE/import.out" 2>&1 || { tail -40 "$STATE/import.out"; fail "import.sql failed."; }
psql_su scoutguide -At -f /tmp/migrate_legacy/report.sql >"$STATE/report.md"
log "Import done. The report is in $STATE/report.md."

for pair in "scout_app:$APP_PW" "scout_explorer:$EXPLORER_PW" "scout_readonly:$READONLY_PW"; do
  printf "ALTER ROLE %s LOGIN PASSWORD '%s';\n" "${pair%%:*}" "${pair#*:}" | psql_su postgres
done

fi

log "Apply the new migrations and load the seeds."
docker rm -f dbmate-scout-local >/dev/null 2>&1 || true
docker create --name dbmate-scout-local --network "$NET" \
  -e DATABASE_URL="postgres://scout_owner:$OWNER_PW@db:5432/scoutguide?sslmode=disable" \
  "$DBMATE_IMAGE" --no-dump-schema --migrations-dir /tmp/migrations migrate >/dev/null
docker cp "$SCOUT_DIR/db/migrations/." dbmate-scout-local:/tmp/migrations >/dev/null
docker start -a dbmate-scout-local
docker rm -f dbmate-scout-local >/dev/null
for seed in "$SCOUT_DIR"/db/seeds/*.sql; do psql_su scoutguide -o /dev/null <"$seed"; done

# Set SCOUT_LOCAL_ORIGIN=https://test.scoutguide.net to use the test tunnel. The default is the local address.
ORIGIN="${SCOUT_LOCAL_ORIGIN:-http://localhost:55480}"

log "Build the app image."
docker build -q --target app -t scout-app:local "$SCOUT_DIR" >/dev/null

log "Start the app."
# The production tunnel sends app.scoutguide.net to http://backend:8000. The alias lets this Mac serve it.
docker run -d --name "$APP" --network "$NET" --network-alias backend -p 127.0.0.1:55480:8000 \
  -e SCOUT_SESSION_KEY="$SESSION_KEY" -e SCOUT_SECRET_STORE_KEY="$STORE_KEY" -e SCOUT_AI_KEY_STORE_KEY="$AI_KEY" \
  -e SCOUT_DB_APP_PASSWORD="$APP_PW" -e SCOUT_DB_EXPLORER_PASSWORD="$EXPLORER_PW" \
  -e SCOUT_DB_READONLY_PASSWORD="$READONLY_PW" -e SCOUT_DB_HOST=db \
  -e SCOUT_PUBLIC_ORIGIN="$ORIGIN" \
  --entrypoint uvicorn scout-app:local scout.main:app --host 0.0.0.0 --port 8000 >/dev/null
sleep 5
docker logs "$APP" 2>&1 | tail -5

# Optional: run the production tunnel on this Mac. The Keychain item scout-guide-app-tunnel-token holds its token.
TUNNEL=scout-tunnel-local
if [[ "${SCOUT_LOCAL_TUNNEL:-}" == "on" ]]; then
  docker rm -f "$TUNNEL" >/dev/null 2>&1 || true
  TUNNEL_TOKEN="$(security find-generic-password -s scout-guide-app-tunnel-token -w)" \
    docker run -d --name "$TUNNEL" --restart unless-stopped --network "$NET" -e TUNNEL_TOKEN \
    "$(sed -n 's/^ARG CLOUDFLARED_IMAGE=//p' "$SCOUT_DIR/Dockerfile")" tunnel --no-autoupdate run >/dev/null
  log "The tunnel container $TUNNEL runs."
fi
log "Scout runs at $ORIGIN (local port 55480)."
