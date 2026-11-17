#!/usr/bin/env bash
# Worker job (work package W-01). Two parts:
#   1. Database tests of scout/tests/jobs on an empty postgis:16-3.6 server: queues and reserved slot,
#      global pause (E-10), block pause after a restart (E-12), interrupted runs, heartbeat, reprocess.
#   2. Compose test: the profile "worker" starts the worker from the app image. The worker becomes healthy,
#      writes heartbeat rows, resolves each portal name to 0.0.0.0 (E-4) and stops in the grace time.
#      DB-BACKUP (C5): the backup job writes a set that decrypts with backup-lib.sh and restores.
#
# Usage:
#   worker.sh            Both parts.
#   worker.sh --tests    Part 1 only.
#   worker.sh --compose  Part 2 only.
#
# Environment:
#   CI_TAG              Unique suffix for names. Default: w-01-<process id>.
#   WORKER_DB_PORT      Local port of the part 1 test server on 127.0.0.1. Default: 55532.
#   WORKER_TEST_IMAGE   Use this app image in part 2 and do not build one.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

MODE="${1:-all}"
CI_TAG="$(tr 'A-Z_' 'a-z-' <<<"${CI_TAG:-w-01-$$}")"
WORKER_DB_PORT="${WORKER_DB_PORT:-55532}"
OPS="$SCOUT_DIR/ops"

run_tests() {
  local name="pg-$CI_TAG" pw="ci-only-$RANDOM$RANDOM" ready=0 i rc=0
  log "Start $name from $POSTGIS_IMAGE on 127.0.0.1:$WORKER_DB_PORT."
  docker run -d --name "$name" --platform "${PG_PLATFORM:-linux/amd64}" -p "127.0.0.1:$WORKER_DB_PORT:5432" \
    -e POSTGRES_PASSWORD="$pw" "$POSTGIS_IMAGE" >/dev/null
  # Remove only the container that this script started, with its anonymous data volume.
  # shellcheck disable=SC2064
  trap "docker rm -fv '$name' >/dev/null 2>&1 || true" EXIT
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
    # DB-BACKUP: the backup tests run pg_dump and pg_restore of the server image in this container.
    SCOUT_TEST_PG_URL="postgresql://postgres:$pw@127.0.0.1:$WORKER_DB_PORT/postgres" SCOUT_TEST_REQUIRE_DB=1 \
      SCOUT_TEST_PG_CONTAINER="$name" uv run --locked pytest tests/jobs -q
  ) || rc=$?
  docker rm -fv "$name" >/dev/null 2>&1 || true
  trap - EXIT
  [[ $rc -eq 0 ]] || fail "The worker database tests failed."
  log "PASS: the worker database tests (queues, E-10, E-12, interrupted runs, heartbeat, reprocess)."
}

run_compose() {
  local work img pw_super pw_owner pw_worker pw_backup id n status set_dir manifest dump
  # Docker on a Mac (Colima) shares the home folder, not the system temporary folder.
  work="${OPS_TEST_WORK_BASE:-$HOME/.cache/scout-ops-tests}/$CI_TAG"
  rm -rf "$work"
  mkdir -p "$work"
  work="$(cd "$work" && pwd)"
  img="${WORKER_TEST_IMAGE:-}"
  if [[ -z "$img" ]]; then
    img="scout-app:$CI_TAG"
    log "Build the app image $img."
    docker build -q --target app -t "$img" "$SCOUT_DIR" >/dev/null
  fi

  mkdir -p "$work/env" "$work/secrets" "$work/state" "$work/tiles" "$work/backups"
  # DB-BACKUP: the worker (uid 10001) writes the backup sets here. The test cannot chown, so the folder is open.
  chmod 777 "$work/backups"
  pw_super="t$(openssl rand -hex 12)"
  pw_owner="t$(openssl rand -hex 12)"
  pw_worker="t$(openssl rand -hex 12)"
  pw_backup="t$(openssl rand -hex 12)"
  printf 'POSTGRES_PASSWORD=%s\nPOSTGRES_DB=scoutguide\n' "$pw_super" >"$work/env/db.env"
  printf 'DATABASE_URL=postgres://scout_owner:%s@db:5432/scoutguide?sslmode=disable\n' "$pw_owner" >"$work/env/migrate.env"
  printf 'SCOUT_DB_WORKER_PASSWORD=%s\nSCOUT_DB_BACKUP_PASSWORD=%s\n' "$pw_worker" "$pw_backup" >"$work/env/worker.env"
  : >"$work/env/app.env"
  : >"$work/env/mail.env"
  : >"$work/secrets/realtyapi_key"
  : >"$work/secrets/anthropic_key"
  openssl rand -base64 48 >"$work/secrets/backup_passphrase"

  export SCOUT_HOST_ENV="$work/none.env"
  export SCOUT_COMPOSE_PROJECT="scoutv2-$CI_TAG"
  export SCOUT_COMPOSE_OVERRIDE="$OPS/tests/compose.test.yml"
  export SCOUT_ENV_DIR="$work/env" SCOUT_STATE_DIR="$work/state" SCOUT_SECRETS_DIR="$work/secrets"
  export SCOUT_TILES_DIR="$work/tiles" SCOUT_APP_IMAGE="$img" SCOUT_BRIDGE_PREFIX="w${CI_TAG: -6}"
  export SCOUT_DB_BACKUP_DIR="$work/backups"
  # shellcheck source=../lib/common.sh
  source "$OPS/lib/common.sh"
  load_host_env
  # shellcheck disable=SC2064
  on_exit "dc --profile worker --profile tools down -v --remove-orphans >/dev/null 2>&1; rm -rf '$work'"
  [[ -z "${WORKER_TEST_IMAGE:-}" ]] && on_exit "docker rmi -f '$img' >/dev/null 2>&1"
  # The backup files belong to uid 10001. Remove them as root in a container before the folder goes.
  on_exit "docker run --rm --user 0 --entrypoint rm -v '$work/backups:/b' '$img' -rf /b/daily >/dev/null 2>&1"

  log "C1: without a profile, compose has no worker. With COMPOSE_PROFILES=worker, it has the worker."
  [[ "$(dc config --services | sort | tr '\n' ' ')" == "app db " ]] || fail "C1: the default services are not db and app."
  # Keep the full output first. With pipefail, "grep -q" can stop early and cause SIGPIPE in compose.
  local services
  services="$(COMPOSE_PROFILES=worker dc config --services)" || fail "C1: compose config failed with the profile worker."
  grep -qx worker <<<"$services" || fail "C1: the profile worker has no worker service."
  worker_profile_on && fail "C1: worker_profile_on is true with no COMPOSE_PROFILES."
  COMPOSE_PROFILES="mail, worker" worker_profile_on || fail "C1: worker_profile_on does not find the worker profile."

  log "C2: start db, apply the migrations, start the worker with the profile."
  dc up -d db >/dev/null
  wait_healthy db 300 || fail "C2: the test db did not become healthy."
  sql() { docker exec -i "$(dc ps -q db)" psql -X -q -At -v ON_ERROR_STOP=1 -U postgres -d scoutguide "$@"; }
  sql <"$SCOUT_DIR/db/migrations/0001_p0_03_roles.sql" >/dev/null
  sql -c "ALTER ROLE scout_owner LOGIN PASSWORD '$pw_owner'; ALTER ROLE scout_worker LOGIN PASSWORD '$pw_worker';" >/dev/null
  dc --profile tools run --rm --no-deps migrate >/dev/null || fail "C2: the migrations failed."
  # DB-BACKUP: scout_owner cannot make the role scout_backup. The owner runs this file as the superuser
  # (scout/ops/runbooks/db-backup.md, step 3). The test does the same step.
  [[ "$(sql -c "SELECT count(*) FROM pg_roles WHERE rolname = 'scout_backup'")" == "0" ]] ||
    fail "C2: the migrations as scout_owner made the role scout_backup. Only a superuser can make it."
  sql <"$SCOUT_DIR/db/migrations/1120_db_backup_role.sql" >/dev/null
  sql -c "ALTER ROLE scout_backup LOGIN PASSWORD '$pw_backup';" >/dev/null
  # deploy.sh calls the same function before it starts the worker. The token files do not exist here.
  ensure_agent_trigger_files >/dev/null
  COMPOSE_PROFILES=worker dc up -d --no-deps worker >/dev/null
  if ! wait_healthy worker 180; then
    dc logs --tail 80 worker >&2 || true
    fail "C2: the worker did not become healthy."
  fi
  log "PASS: C2: the profile worker starts the worker. It is healthy."

  log "C3: heartbeat rows, install defaults, no ledger row, E-4 in the worker."
  n="$(sql -c 'SELECT count(*) FROM jobs.worker_heartbeat')"
  [[ "$n" -ge 1 ]] || fail "C3: the worker wrote no heartbeat row."
  [[ "$(sql -c 'SELECT count(*) FROM jobs.procrastinate_workers')" == "2" ]] ||
    fail "C3: the worker did not register two queue workers (interactive and default)."
  [[ "$(sql -c 'SELECT count(*) FROM jobs.provider WHERE enabled')" == "0" ]] || fail "C3: a provider is enabled."
  [[ "$(sql -c "SELECT value FROM ops.setting WHERE key = 'egress.global_pause'")" == "true" ]] ||
    fail "C3: the global pause is not on after install."
  [[ "$(sql -c 'SELECT count(*) FROM jobs.request_log')" == "0" ]] || fail "C3: the ledger has a row."
  check_portal_names worker || fail "C3: E-4 failed in the worker."
  id="$(dc ps -q worker)"
  [[ "$(docker inspect -f '{{.Config.User}}' "$id")" == "scout:scout" ]] || fail "C3: the worker does not run as the user scout."
  [[ "$(docker inspect -f '{{.HostConfig.ReadonlyRootfs}}' "$id")" == "true" ]] || fail "C3: the root file system is not read-only."
  for f in realtyapi_key anthropic_key backup_passphrase; do
    dc exec -T worker test -r "/run/secrets/$f" || fail "C3: the worker cannot read the secret file $f."
  done
  # The three token files are empty placeholders. The mount must exist. The owner sets the read permission.
  for f in "${AGENT_TRIGGER_FILES[@]}"; do
    [[ -f "$work/secrets/$f" && ! -s "$work/secrets/$f" ]] || fail "C3: the empty token file $f was not made."
    dc exec -T worker test -e "/run/secrets/$f" || fail "C3: the worker has no mount for the token file $f."
  done
  log "PASS: C3: $n heartbeat row(s), 2 queue workers, providers disabled, global pause on, 0 ledger rows, E-4, secrets readable."

  log "C5 (DB-BACKUP): the backup job runs in the worker image. The set decrypts with backup-lib.sh and restores."
  dc exec -T worker python -m scout.jobs.db_backup run >/dev/null 2>"$work/backup.err" ||
    { cat "$work/backup.err" >&2; fail "C5: the backup command failed."; }
  [[ "$(sql -c "SELECT outcome FROM ops.backup_log WHERE kind = 'dump' AND target = 'worker' ORDER BY id DESC LIMIT 1")" == "ok" ]] ||
    fail "C5: ops.backup_log has no ok row of the worker."
  set_dir="$work/b-check"
  mkdir -p "$set_dir"
  # The set belongs to uid 10001 with mode 600. Copy it as root for the checks of this script.
  docker run --rm --user 0 --entrypoint sh -v "$work/backups:/b:ro" -v "$set_dir:/o" "$img" \
    -c "cp /b/daily/scout-*.dump.enc /b/daily/scout-*.manifest /o/ && chmod 644 /o/*" ||
    fail "C5: the backup folder has no set."
  manifest="$(find "$set_dir" -name 'scout-*.manifest' | head -1)"
  dump="${manifest%.manifest}.dump.enc"
  [[ -f "$manifest" && -f "$dump" ]] || fail "C5: the set is not complete."
  grep -q "^file=$(basename "$dump") $(openssl dgst -sha256 -r "$dump" | cut -d' ' -f1) " "$manifest" ||
    fail "C5: the SHA-256 in the manifest does not agree with the dump."
  # shellcheck source=../backup/backup-lib.sh
  source "$OPS/backup/backup-lib.sh"
  # Keep the full list first. With pipefail, "grep -q" can stop early and cause SIGPIPE.
  local listing
  listing="$(SCOUT_BACKUP_PASSPHRASE_FILE="$work/secrets/backup_passphrase" decrypt_from "$dump" |
    docker exec -i "$(dc ps -q db)" pg_restore --list)" || fail "C5: the dump does not decrypt with backup-lib.sh."
  grep -q "TABLE auth app_user" <<<"$listing" || fail "C5: the dump has no auth table."
  sql -c "CREATE DATABASE c5_restore" >/dev/null
  SCOUT_BACKUP_PASSPHRASE_FILE="$work/secrets/backup_passphrase" decrypt_from "$dump" |
    docker exec -i "$(dc ps -q db)" pg_restore -U postgres -d c5_restore --exit-on-error ||
    fail "C5: the dump does not restore into an empty database."
  [[ "$(docker exec "$(dc ps -q db)" psql -X -At -U postgres -d c5_restore -c "SELECT count(*) FROM public.schema_migrations")" -ge 1 ]] ||
    fail "C5: the restored database has no migration rows."
  log "PASS: C5: an encrypted, checked set in the backup folder. It decrypts with backup-lib.sh and restores."

  log "C4: a graceful stop ends the worker in the grace time and unregisters the queue workers."
  dc stop worker >/dev/null
  status="$(docker inspect -f '{{.State.ExitCode}}' "$id")"
  [[ "$status" == "0" ]] || { dc logs --tail 40 worker >&2; fail "C4: the worker exit code is $status, not 0."; }
  [[ "$(sql -c 'SELECT count(*) FROM jobs.procrastinate_workers')" == "0" ]] ||
    fail "C4: a queue worker row stays after the stop."
  dc logs worker 2>&1 | grep -q "The worker .* stopped." || fail "C4: the log has no stop line."
  log "PASS: C4: the worker stopped with exit code 0."
}

case "$MODE" in
  all)
    run_tests
    run_compose
    ;;
  --tests) run_tests ;;
  --compose) run_compose ;;
  *) fail "Unknown mode '$MODE'. Use --tests, --compose or no argument." ;;
esac
log "Worker checks passed."
