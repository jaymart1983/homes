#!/usr/bin/env bash
# Migration job: apply all migrations to an empty postgis:16-3.6 database with dbmate,
# and check the migration rule of PLAN.md section 4.1 after each migration.
#
# Usage:
#   migrations.sh              Check scout/db/migrations with the list scout/db/readonly-tables.txt.
#   migrations.sh --self-test  Check the fixtures in scout/ops/ci/fixtures/migrations/.
#                              The "good" case must pass. Each "bad-*" case must fail.
#
# Environment:
#   CI_TAG  Unique suffix for the container and network names. Default: "ci-<process id>".
#
# The script needs Docker. It publishes no host port. It removes its container and network at the end.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

CI_TAG="${CI_TAG:-ci-$$}"
PG_NAME="pg-$CI_TAG"
NET_NAME="net-$CI_TAG"
PG_PASSWORD="ci-only-$RANDOM$RANDOM"
WORK_DIR="$(mktemp -d)"

cleanup() {
  docker rm -f -v "$PG_NAME" >/dev/null 2>&1 || true
  docker network rm "$NET_NAME" >/dev/null 2>&1 || true
  rm -rf "$WORK_DIR"
}
trap cleanup EXIT

psql_db() {
  # Run SQL from stdin as the superuser in database $1. Extra arguments go to psql.
  local db="$1"
  shift
  docker exec -i "$PG_NAME" psql -X -q -U postgres -d "$db" -v ON_ERROR_STOP=1 "$@"
}

start_db() {
  log "Start $PG_NAME from $POSTGIS_IMAGE (no host port)."
  docker network create "$NET_NAME" >/dev/null
  docker run -d --name "$PG_NAME" --platform "${PG_PLATFORM:-linux/amd64}" --network "$NET_NAME" --network-alias pg \
    -e POSTGRES_PASSWORD="$PG_PASSWORD" "$POSTGIS_IMAGE" >/dev/null
  local i
  for i in $(seq 1 120); do
    # The init server listens on no TCP port. A TCP probe succeeds only on the final server.
    if docker exec "$PG_NAME" pg_isready -q -h 127.0.0.1 -U postgres 2>/dev/null; then
      log "The database is ready after about $i seconds."
      return 0
    fi
    sleep 1
  done
  docker logs "$PG_NAME" | tail -20 >&2
  fail "The database did not start in 120 seconds."
}

load_list_sql() {
  # Print SQL that fills the temporary table ci_readonly from the list file $1.
  # A line "~schema.table" names a table that a later migration drops. The table counts as listed while it
  # exists. After the last migration it must not exist.
  local list="$1" name dropped
  echo "CREATE TEMP TABLE ci_readonly (name text PRIMARY KEY, dropped boolean NOT NULL DEFAULT false);"
  if [[ -f "$list" ]]; then
    while IFS= read -r name || [[ -n "$name" ]]; do
      name="${name%%#*}"
      name="$(echo "$name" | tr -d '[:space:]')"
      [[ -z "$name" ]] && continue
      dropped=false
      if [[ "$name" == "~"* ]]; then
        dropped=true
        name="${name#\~}"
      fi
      [[ "$name" =~ ^[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*$ ]] || fail "Bad line in $list: '$name'. Use schema.table."
      echo "INSERT INTO ci_readonly VALUES ('$name', $dropped);"
    done <"$list"
  fi
}

rule_check() {
  # Print the violations for database $1. Arguments: database, list file, final flag (0 or 1).
  local db="$1" list="$2" final="$3"
  { load_list_sql "$list"; cat "$SCOUT_DIR/ops/ci/migration-rule.sql"; } |
    psql_db "$db" -At -v final="$final"
}

dbmate_migrate() {
  # Apply the migration files in folder $2 to database $1 with dbmate.
  local db="$1" dir="$2" ctr="dbmate-$CI_TAG"
  docker rm -f -v "$ctr" >/dev/null 2>&1 || true
  docker create --name "$ctr" --network "$NET_NAME" \
    -e DATABASE_URL="postgres://postgres:$PG_PASSWORD@pg:5432/$db?sslmode=disable" \
    "$DBMATE_IMAGE" --no-dump-schema --migrations-dir /tmp/migrations migrate --strict >/dev/null
  docker cp "$dir/." "$ctr:/tmp/migrations" >/dev/null
  local rc=0
  docker start -a "$ctr" || rc=$?
  docker rm -f -v "$ctr" >/dev/null 2>&1 || true
  return "$rc"
}

run_case() {
  # Apply each migration of folder $2 one at a time to a new empty database $1.
  # Check the rule after each migration. Return 1 at the first violation or failed migration.
  local db="$1" src="$2" list="$3" stage="$WORK_DIR/$1"
  mkdir -p "$stage"
  echo "CREATE DATABASE $db TEMPLATE template0;" | psql_db postgres

  local files=()
  if [[ -d "$src" ]]; then
    while IFS= read -r f; do files+=("$f"); done < <(find "$src" -maxdepth 1 -name '*.sql' | sort)
  fi
  if [[ ${#files[@]} -eq 0 ]]; then
    # dbmate refuses an empty folder. The rule check below still runs on the empty database.
    log "[$db] No migration files in $src. Only the rule check runs."
  fi

  local n=0 f out final
  for f in "${files[@]}"; do
    n=$((n + 1))
    cp "$f" "$stage/"
    log "[$db] Apply $(basename "$f")."
    if ! dbmate_migrate "$db" "$stage"; then
      log "[$db] dbmate failed on $(basename "$f")."
      return 1
    fi
    final=0
    [[ $n -eq ${#files[@]} ]] && final=1
    out="$(rule_check "$db" "$list" "$final")"
    if [[ -n "$out" ]]; then
      log "[$db] The migration rule fails after $(basename "$f"):"
      sed 's/^/  - /' <<<"$out"
      return 1
    fi
  done
  out="$(rule_check "$db" "$list" 1)"
  if [[ -n "$out" ]]; then
    log "[$db] The migration rule fails after the last migration:"
    sed 's/^/  - /' <<<"$out"
    return 1
  fi
  log "[$db] All ${#files[@]} migration(s) applied. The migration rule holds."
  return 0
}

self_test() {
  local fx="$SCOUT_DIR/ops/ci/fixtures/migrations" good_list case dir
  good_list="$fx/good/readonly-tables.txt"
  run_case case_good "$fx/good" "$good_list" || fail "The good fixture failed. The check is wrong."
  for dir in "$fx"/bad-*; do
    case="$(basename "$dir" | tr '-' '_')"
    # A bad case is the good migrations plus the files of the bad folder.
    mkdir -p "$WORK_DIR/src_$case"
    cp "$fx/good/"*.sql "$dir/"*.sql "$WORK_DIR/src_$case/"
    local list="$good_list"
    [[ -f "$dir/readonly-tables.txt" ]] && list="$dir/readonly-tables.txt"
    if run_case "$case" "$WORK_DIR/src_$case" "$list"; then
      fail "The fixture $(basename "$dir") passed. The check must reject it."
    fi
    log "The fixture $(basename "$dir") fails, as expected."
  done
  log "The migration rule self-test passed."
}

start_db
docker exec "$PG_NAME" psql -X -At -U postgres -c "SELECT version();"
if [[ "${1:-}" == "--self-test" ]]; then
  self_test
else
  run_case scoutguide "$SCOUT_DIR/db/migrations" "$SCOUT_DIR/db/readonly-tables.txt" ||
    fail "The migration job failed."
  # Seed files. Each seed must be idempotent, so the job loads each seed two times.
  for pass in 1 2; do
    for s in "$SCOUT_DIR"/db/seeds/*.sql; do
      [[ -e "$s" ]] || continue
      log "[scoutguide] Load the seed $(basename "$s") (pass $pass)."
      psql_db scoutguide -o /dev/null <"$s" || fail "The seed $(basename "$s") failed."
    done
  done
  # Database checks of the work packages. Each file raises an error on a failure.
  for t in "$SCOUT_DIR"/db/tests/*.sql; do
    [[ -e "$t" ]] || continue
    log "[scoutguide] Run the checks in $(basename "$t")."
    psql_db scoutguide -o /dev/null <"$t" || fail "The checks in $(basename "$t") failed."
  done
  log "The migration job passed."
fi
