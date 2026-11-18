#!/usr/bin/env bash
# Shared helpers for the host scripts in scout/ops/. Source this file. Do not run it.
#
# The host scripts run on the Unraid host as root. They need bash 4 or later, GNU coreutils,
# openssl, Docker with the compose plugin, and rclone for the remote copy.
#
# Settings come from the host env file. The default path is /mnt/user/appdata/scout/env/host.env.
# The variable SCOUT_HOST_ENV can give another path. A variable that is already set in the
# environment wins over the file. An empty value in the file means "use the default".

set -euo pipefail
# A command substitution stops at the first error too.
shopt -s inherit_errexit

OPS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export OPS_DIR

# Portal host names that must resolve to 0.0.0.0 in app and worker (check E-4).
# Keep this list equal to the list x-portal-hosts in scout/ops/compose.yml.
PORTAL_HOSTS=(
  redfin.com www.redfin.com ssl.cdn-redfin.com cdn-redfin.com
  zillow.com www.zillow.com photos.zillowstatic.com zillowstatic.com
  realtor.com www.realtor.com ap.rdcpix.com rdcpix.com
  homes.com www.homes.com trulia.com www.trulia.com
)

ts() { date -u +%Y-%m-%dT%H:%M:%SZ; }
log() { printf '%s [%s] %s\n' "$(ts)" "${SCRIPT_NAME:-scout-ops}" "$*" >&2; }
die() {
  printf '%s [%s] ERROR: %s\n' "$(ts)" "${SCRIPT_NAME:-scout-ops}" "$*" >&2
  exit 1
}

load_host_env() {
  # Read KEY=VALUE lines from the host env file. Do not run the file as code.
  local file="${SCOUT_HOST_ENV:-/mnt/user/appdata/scout/env/host.env}" line key value
  if [[ -f "$file" ]]; then
    while IFS= read -r line || [[ -n "$line" ]]; do
      [[ "$line" =~ ^[[:space:]]*(#|$) ]] && continue
      [[ "$line" =~ ^([A-Z][A-Z0-9_]*)=(.*)$ ]] || die "Bad line in $file. Use KEY=VALUE."
      key="${BASH_REMATCH[1]}"
      value="${BASH_REMATCH[2]}"
      value="${value%\"}"
      value="${value#\"}"
      [[ -z "$value" ]] && continue
      [[ -n "${!key:-}" ]] && continue
      export "$key=$value"
    done <"$file"
  fi

  export SCOUT_COMPOSE_PROJECT="${SCOUT_COMPOSE_PROJECT:-scoutv2}"
  export SCOUT_ENV_DIR="${SCOUT_ENV_DIR:-/mnt/user/appdata/scout/env}"
  export SCOUT_STATE_DIR="${SCOUT_STATE_DIR:-/mnt/user/appdata/scout/state}"
  export SCOUT_SECRETS_DIR="${SCOUT_SECRETS_DIR:-/mnt/user/appdata/scout/secrets}"
  export SCOUT_TILES_DIR="${SCOUT_TILES_DIR:-/mnt/user/appdata/scout/tiles}"
  export SCOUT_PGDATA="${SCOUT_PGDATA:-/mnt/cache/appdata/scout/pgdata}"
  export SCOUT_BACKUP_DIR="${SCOUT_BACKUP_DIR:-/mnt/user/backups/scout}"
  export SCOUT_BACKUP_PASSPHRASE_FILE="${SCOUT_BACKUP_PASSPHRASE_FILE:-$SCOUT_SECRETS_DIR/backup_passphrase}"
  export SCOUT_BACKUP_REMOTE="${SCOUT_BACKUP_REMOTE:-}"
  export SCOUT_BACKUP_REMOTE_TARGET="${SCOUT_BACKUP_REMOTE_TARGET:-r2}"
  export SCOUT_DB_SUPERUSER="${SCOUT_DB_SUPERUSER:-postgres}"
  export SCOUT_DB_NAME="${SCOUT_DB_NAME:-scoutguide}"
  export SCOUT_HEALTH_TIMEOUT="${SCOUT_HEALTH_TIMEOUT:-180}"
  export SCOUT_CAPTURE_DIR="${SCOUT_CAPTURE_DIR:-/mnt/user/backups/scout/captures}"
  export RCLONE="${RCLONE:-rclone}"
}

dc() {
  # Run docker compose for the Scout project. Tests add a second file in SCOUT_COMPOSE_OVERRIDE.
  # The app image is SCOUT_APP_IMAGE if the caller set it. Else it is the image in state/release.env.
  # Before the first deploy, the image is the placeholder "scout-app:no-release". Commands such as
  # "ps" and "logs" work with it. A command that starts the app then fails with "pull access denied".
  local files=(-f "$OPS_DIR/compose.yml") img="${SCOUT_APP_IMAGE:-}"
  if [[ -n "${SCOUT_COMPOSE_OVERRIDE:-}" ]]; then
    files+=(-f "$SCOUT_COMPOSE_OVERRIDE")
  fi
  if [[ -z "$img" && -f "$SCOUT_STATE_DIR/release.env" ]]; then
    img="$(sed -n 's/^SCOUT_APP_IMAGE=//p' "$SCOUT_STATE_DIR/release.env" | tail -1)"
  fi
  SCOUT_APP_IMAGE="${img:-scout-app:no-release}" docker compose -p "$SCOUT_COMPOSE_PROJECT" "${files[@]}" "$@"
}

worker_profile_on() {
  # Return 0 if COMPOSE_PROFILES (from host.env) has the profile "worker" (work package W-01).
  local profiles="${COMPOSE_PROFILES:-}"
  [[ ",${profiles// /}," == *",worker,"* ]]
}

# Token files of the cloud tasks, of the email sender (AIR-PLAN S4, cf_email_token) and of the Google Places key
# (google_places_key, runbook google-places.md).
# compose.yml mounts each one in the worker as a file secret.
AGENT_TRIGGER_FILES=(agent_trigger_favorite agent_trigger_candidates agent_trigger_area agent_trigger_air cf_email_token
  google_places_key)
# The worker runs as this uid and gid (user scout of the image, scout/ops/runbooks/worker.md).
WORKER_UID_GID="10001:10001"

ensure_agent_trigger_files() {
  # Make an empty file for each absent token file in SCOUT_SECRETS_DIR. Compose cannot start the worker
  # when the source file of a secret is absent. An empty file means "no token" for the worker.
  # The function never changes a file that exists.
  local f path
  [[ -d "$SCOUT_SECRETS_DIR" ]] || die "The folder $SCOUT_SECRETS_DIR does not exist. Read scout/ops/runbooks/worker.md, step 2."
  for f in "${AGENT_TRIGGER_FILES[@]}"; do
    path="$SCOUT_SECRETS_DIR/$f"
    [[ -e "$path" ]] && continue
    install -m 400 /dev/null "$path" || die "Cannot make the empty token file $path."
    # Only root can give the file to the worker user. A test run without root keeps the owner.
    if [[ "$(id -u)" == "0" ]]; then
      chown "$WORKER_UID_GID" "$path" || die "Cannot set the owner of $path."
    fi
    log "Made the empty token file $path. Its task fires nothing until the owner writes a token."
  done
}

container_id() {
  # Print the container ID of service $1. Print nothing if it does not exist.
  dc ps -a -q "$1" 2>/dev/null | head -1
}

db_ctr() {
  local id
  id="$(dc ps -q db 2>/dev/null | head -1)"
  [[ -n "$id" ]] || die "The db container does not run. Start it with: dc.sh up -d db"
  printf '%s\n' "$id"
}

db_psql() {
  # Run SQL from stdin in database $1 as the superuser, over the local socket in the db container.
  local dbname="$1"
  shift
  docker exec -i "$(db_ctr)" psql -X -q -v ON_ERROR_STOP=1 -U "$SCOUT_DB_SUPERUSER" -d "$dbname" "$@"
}

sql_quote() {
  # Print $1 as an SQL text literal. Print NULL for an empty value.
  if [[ -z "$1" ]]; then
    printf 'NULL'
  else
    printf "'%s'" "${1//\'/\'\'}"
  fi
}

wait_healthy() {
  # Wait until the container of service $1 is healthy. Give up after $2 seconds.
  # Return 1 if the container is unhealthy, restarts, stops, or the time ends.
  local svc="$1" limit="$2" id status restarts running waited=0
  while ((waited < limit)); do
    id="$(container_id "$svc")"
    if [[ -n "$id" ]]; then
      status="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$id" 2>/dev/null || echo gone)"
      restarts="$(docker inspect -f '{{.RestartCount}}' "$id" 2>/dev/null || echo 0)"
      running="$(docker inspect -f '{{.State.Running}}' "$id" 2>/dev/null || echo false)"
      case "$status" in
        healthy) return 0 ;;
        unhealthy)
          log "The service $svc is unhealthy."
          return 1
          ;;
      esac
      if [[ "$restarts" != "0" ]]; then
        log "The service $svc restarted $restarts time(s). It does not start correctly."
        return 1
      fi
      if [[ "$running" != "true" && "$status" != "starting" ]]; then
        log "The service $svc does not run."
        return 1
      fi
    fi
    sleep 2
    waited=$((waited + 2))
  done
  log "The service $svc did not become healthy in $limit seconds."
  return 1
}

check_portal_names() {
  # Check E-4 in the running container of service $1. Each portal name must resolve to 0.0.0.0 or :: only.
  local svc="$1" id host out bad=0
  id="$(dc ps -q "$svc" | head -1)"
  [[ -n "$id" ]] || die "The service $svc does not run. E-4 cannot run."
  for host in "${PORTAL_HOSTS[@]}"; do
    out="$(docker exec "$id" getent ahosts "$host" 2>/dev/null | awk '{print $1}' | sort -u | tr '\n' ' ' || true)"
    if [[ -z "$out" ]] || grep -qvE '^((0\.0\.0\.0|::) )+$' <<<"$out"; then
      log "E-4 FAILED in $svc: $host resolves to '${out:-nothing}'."
      bad=1
    fi
  done
  [[ $bad -eq 0 ]] || return 1
  log "E-4 passed in $svc: ${#PORTAL_HOSTS[@]} portal names resolve to 0.0.0.0 or :: only."
}

check_no_host_port() {
  # Fail if a container of the Scout project publishes a host port.
  local ids id ports bad=0
  ids="$(docker ps -a -q --filter "label=com.docker.compose.project=$SCOUT_COMPOSE_PROJECT")"
  for id in $ids; do
    ports="$(docker inspect -f '{{range $p, $b := .HostConfig.PortBindings}}{{$p}} {{end}}' "$id")"
    if [[ -n "${ports// /}" ]]; then
      log "The container $(docker inspect -f '{{.Name}}' "$id") publishes host ports: $ports"
      bad=1
    fi
  done
  [[ $bad -eq 0 ]] || return 1
  log "No container of the project $SCOUT_COMPOSE_PROJECT publishes a host port."
}

EXIT_HOOKS=()
run_exit_hooks() {
  local i
  for ((i = ${#EXIT_HOOKS[@]} - 1; i >= 0; i--)); do
    eval "${EXIT_HOOKS[$i]}" || true
  done
}
trap run_exit_hooks EXIT
on_exit() {
  # Add one shell command to run when the script ends. The last command added runs first.
  EXIT_HOOKS+=("$1")
}

boot_id() {
  # Print an ID that changes at each boot of the host. Print "-" if the host has no such ID.
  cat /proc/sys/kernel/random/boot_id 2>/dev/null || printf -- '-\n'
}

try_lock() {
  # Allow one deploy, rollback or backup at a time.
  # Return 0 if the script has the lock. Return 1 and set LOCK_ERROR if another script holds it.
  # A child script of a script that holds the lock gets SCOUT_LOCK_HELD=1 and skips the lock.
  LOCK_ERROR=""
  [[ "${SCOUT_LOCK_HELD:-0}" == "1" ]] && return 0
  local lock="$SCOUT_STATE_DIR/ops.lock" owner="" pid="" boot=""
  mkdir -p "$SCOUT_STATE_DIR"

  if command -v flock >/dev/null 2>&1; then
    # The Linux host uses flock on file descriptor 9. The kernel releases the lock when the process ends.
    # This is also true after SIGKILL, a power loss or a reboot. Thus a lock never stays after its owner.
    # Do not remove the lock file. Another script can hold a lock on it.
    exec 9>>"$lock"
    if ! flock -n 9; then
      owner="$(head -c 200 "$lock" 2>/dev/null | tr -d '\n' || true)"
      exec 9>&-
      LOCK_ERROR="Another ops script holds the lock $lock now (owner: ${owner:-unknown})."
      return 1
    fi
    printf '%s %s %s\n' "$$" "$(boot_id)" "${SCRIPT_NAME:-}" >"$lock"
    return 0
  fi

  # A host with no flock (for example macOS for local tests) uses a folder. mkdir is atomic.
  # The owner file holds the process ID and the boot ID. A lock of a stopped process or an earlier boot is stale.
  if ! mkdir "$lock" 2>/dev/null; then
    read -r pid boot _ <"$lock/owner" 2>/dev/null || true
    if [[ -z "$pid" ]]; then
      # The owner can be between mkdir and the write of the owner file. Wait for 60 seconds before removal.
      if [[ -z "$(find "$lock" -maxdepth 0 -mmin +1 2>/dev/null)" ]]; then
        LOCK_ERROR="Another ops script takes the lock $lock now."
        return 1
      fi
    elif [[ "$boot" == "$(boot_id)" ]] && kill -0 "$pid" 2>/dev/null; then
      LOCK_ERROR="Another ops script holds the lock $lock now (process $pid)."
      return 1
    fi
    log "Remove the stale lock $lock (process ${pid:-unknown} does not run)."
    rm -rf "$lock"
    if ! mkdir "$lock" 2>/dev/null; then
      LOCK_ERROR="Another ops script took the lock $lock first."
      return 1
    fi
  fi
  printf '%s %s %s\n' "$$" "$(boot_id)" "${SCRIPT_NAME:-}" >"$lock/owner"
  on_exit "rm -rf '$lock'"
}

take_lock() {
  # Get the lock or stop the script.
  try_lock || die "$LOCK_ERROR"
}
