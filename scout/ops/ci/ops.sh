#!/usr/bin/env bash
# Ops job (work package P0-08a). Tests the compose file, the env templates and the host scripts.
#
# Usage:
#   ops.sh           Static checks and the full runtime test.
#   ops.sh --static  Static checks only. They need docker compose, but no container.
#
# Static checks:
#   S1. Each env template lists each key with no value.
#   S2. "docker compose -p scoutv2 config" is valid with all profiles. No service publishes a host port.
#   S3. Each portal name maps to 0.0.0.0 and :: in app, worker, mail and migrate. The list equals PORTAL_HOSTS.
#   S4. Without a profile, compose starts db and app only. The tiles folder is mounted read-only in app.
#   S5. Secrets for each container: the app has no worker or owner credential. The worker has no app secret.
#   S6. Only one ops script holds the lock. The lock of a killed process (SIGKILL) does not block the next script.
# Runtime test (temporary database, local registry, local S3 mock):
#   R1. deploy.sh: dump, pull by digest, migrations one time, start app, health check, E-4, no host port.
#   R2. A failing migration leaves the old version running with no restart loop.
#   R3. An app that is not healthy causes an automatic rollback. rollback.sh switches the release.
#   R4. backup.sh writes an encrypted set to the local folder and the S3 mock, and writes ops.backup_log.
#       A backup.sh with no lock writes an ops.backup_log error row.
#   R5. restore-test.sh into an empty database gives equal row counts. A changed file or count fails.
#   R6. The retention keeps 7 daily, 4 weekly and 6 monthly sets, local and remote.
#
# Environment:
#   CI_TAG          Unique suffix for names. Default: p0-08a-<process id>.
#   OPS_REG_PORT    Host port of the local registry on 127.0.0.1. Default: 55418.
#   OPS_TEST_IMAGE  Use this app image and do not build one.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

OPS="$SCOUT_DIR/ops"
RCLONE_IMAGE="rclone/rclone:1.75.2@sha256:2687085f718d3c628f7fdfb77c52a1d344332aed543110bb88088f2c70d43eb5"
REGISTRY_IMAGE="registry:3.1.1@sha256:325b4b29b041e82803abeb703e201655e4e23ab83264ec1a7c9ddb0a5b14a6e0"
export RCLONE_IMAGE

CI_TAG="$(tr 'A-Z_' 'a-z-' <<<"${CI_TAG:-p0-08a-$$}")"
WORK="${OPS_TEST_WORK_BASE:-$HOME/.cache/scout-ops-tests}/$CI_TAG"
mkdir -p "$WORK"
WORK="$(cd "$WORK" && pwd)"
# The runtime test replaces this trap with a full cleanup.
trap 'rm -rf "$WORK"' EXIT

pass() { printf '[ci] PASS: %s\n' "$*"; }

# ---------------------------------------------------------------- static checks
check_env_templates() {
  local f n bad=0 line
  for f in "$OPS"/env/*.env.example; do
    n=0
    while IFS= read -r line || [[ -n "$line" ]]; do
      [[ "$line" =~ ^[[:space:]]*(#|$) ]] && continue
      if [[ "$line" =~ ^[A-Z][A-Z0-9_]*=$ ]]; then
        n=$((n + 1))
      else
        log "$(basename "$f"): the line '${line%%=*}=...' has a value or a bad form."
        bad=1
      fi
    done <"$f"
    [[ $n -gt 0 ]] || { log "$(basename "$f") lists no key."; bad=1; }
  done
  [[ $bad -eq 0 ]] || fail "S1: an env template has a value or a bad line."
  pass "S1: each env template lists each key with no value."
}

compose_env_dir() {
  # Copy the templates to a folder as the real file names. Compose needs each env file to exist.
  local d="$WORK/env-templates" f
  mkdir -p "$d"
  for f in "$OPS"/env/*.env.example; do cp "$f" "$d/$(basename "${f%.example}")"; done
  printf '%s\n' "$d"
}

check_compose_static() {
  local envdir json_all json_default
  envdir="$(compose_env_dir)"
  json_all="$WORK/compose-all.json"
  json_default="$WORK/compose-default.json"
  (
    unset SCOUT_TILES_DIR
    export SCOUT_ENV_DIR="$envdir"
    export SCOUT_APP_IMAGE="ghcr.io/example/scout-app@sha256:0000000000000000000000000000000000000000000000000000000000000000"
    docker compose -p scoutv2 -f "$OPS/compose.yml" --profile worker --profile mail --profile tools config --format json >"$json_all"
    docker compose -p scoutv2 -f "$OPS/compose.yml" config --format json >"$json_default"
  ) || fail "S2: docker compose -p scoutv2 config is not valid."
  pass "S2: docker compose -p scoutv2 config is valid (all profiles)."

  # shellcheck disable=SC2016
  python3 - "$json_all" "$json_default" "$OPS/lib/common.sh" "$OPS/env" <<'PY' || fail "S2 to S5 failed. Read the lines above."
import json, re, sys, pathlib
all_cfg = json.load(open(sys.argv[1]))
default_cfg = json.load(open(sys.argv[2]))
common = pathlib.Path(sys.argv[3]).read_text()
env_dir = pathlib.Path(sys.argv[4])
errors = []

if all_cfg.get("name") != "scoutv2":
    errors.append("The project name is not scoutv2.")
for name, svc in all_cfg["services"].items():
    if svc.get("ports"):
        errors.append(f"S2: service {name} publishes ports {svc['ports']}.")
print("[ci] PASS: S2: no service publishes a host port." if not any("ports" in e for e in errors) else "")

m = re.search(r"PORTAL_HOSTS=\(\s*(.*?)\)", common, re.S)
portal = sorted(m.group(1).split()) if m else []
if len(portal) < 8:
    errors.append("S3: PORTAL_HOSTS in common.sh is missing or short.")
for name in ("app", "worker", "mail", "migrate"):
    hosts = all_cfg["services"][name].get("extra_hosts", [])
    if isinstance(hosts, dict):
        pairs = {(k, v) for k, vals in hosts.items() for v in (vals if isinstance(vals, list) else [vals])}
    else:
        pairs = {tuple(re.split(r"[=:]", h, maxsplit=1)) for h in hosts}
    names = sorted({h for h, _ in pairs})
    if names != portal:
        errors.append(f"S3: extra_hosts names of {name} differ from PORTAL_HOSTS.")
    for h in portal:
        if (h, "0.0.0.0") not in pairs or (h, "::") not in pairs:
            errors.append(f"S3: {name} does not map {h} to 0.0.0.0 and ::.")
    if any(ip not in ("0.0.0.0", "::") for _, ip in pairs):
        errors.append(f"S3: {name} maps a portal name to an address other than 0.0.0.0 or ::.")
if not any(e.startswith("S3") for e in errors):
    print(f"[ci] PASS: S3: {len(portal)} portal names map to 0.0.0.0 and :: in app, worker, mail and migrate.")

default_services = sorted(default_cfg["services"])
if default_services != ["app", "db"]:
    errors.append(f"S4: without a profile compose starts {default_services}, not db and app only.")
tiles = [v for v in default_cfg["services"]["app"].get("volumes", []) if v.get("target") == "/srv/tiles"]
if not tiles or tiles[0].get("source") != "/mnt/user/appdata/scout/tiles" or not tiles[0].get("read_only"):
    errors.append("S4: app does not mount /mnt/user/appdata/scout/tiles read-only at /srv/tiles.")
if all_cfg["services"]["migrate"].get("restart") not in ("no", None):
    errors.append("S4: the migrate service must have restart 'no'.")
for net in ("data", "mail-app", "mail-ingest"):
    if not all_cfg["networks"][net].get("internal"):
        errors.append(f"S4: the network {net} must be internal.")
if sorted(all_cfg["services"]["db"].get("networks", {})) != ["data"]:
    errors.append("S4: db must be on the network data only.")
if not any(e.startswith("S4") for e in errors):
    print("[ci] PASS: S4: compose starts db and app only. Tiles are read-only. Internal networks hold.")

def keys(name):
    out = set()
    for line in (env_dir / f"{name}.env.example").read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            out.add(line.split("=", 1)[0])
    return out
app_k, worker_k, migrate_k = keys("app"), keys("worker"), keys("migrate")
for k in ("DATABASE_URL", "SCOUT_DB_WORKER_PASSWORD"):
    if k in app_k:
        errors.append(f"S5: app.env must not hold {k}.")
for k in ("SCOUT_SESSION_KEY", "SCOUT_SECRET_STORE_KEY", "TUNNEL_TOKEN", "DATABASE_URL", "SCOUT_DB_APP_PASSWORD"):
    if k in worker_k:
        errors.append(f"S5: worker.env must not hold {k}.")
if migrate_k != {"DATABASE_URL"}:
    errors.append("S5: migrate.env must hold DATABASE_URL only.")
for name, svc in all_cfg["services"].items():
    if name != "worker" and svc.get("secrets"):
        errors.append(f"S5: only the worker may mount file secrets. {name} mounts {svc['secrets']}.")
    # Compose reads the env file into "environment". The keys must be the keys of the own template only.
    own = {"db": "db", "app": "app", "migrate": "migrate", "worker": "worker", "mail": "mail"}[name]
    extra = {"app": {"SCOUT_TILES_DIR"}, "mail": {"STALWART_HEALTHCHECK_URL", "STALWART_PUBLIC_URL"}}.get(name, set())
    got = set(svc.get("environment") or {})
    if got != keys(own) | extra:
        errors.append(f"S5: service {name} must get the keys of {own}.env.example only. Got {sorted(got)}.")
if not any(e.startswith("S5") for e in errors):
    print("[ci] PASS: S5: each container reads its own env file. Only the worker mounts file secrets.")

for e in errors:
    print("[ci] " + e)
sys.exit(1 if errors else 0)
PY
}

start_lock_holder() {
  # Start a process that takes the ops lock in the state folder $1 and keeps it. Set LOCK_HOLDER to its process ID.
  local ready="$1/holder.ready" i
  [[ ! -e "$ready" ]] || fail "The file $ready exists from an earlier holder."
  SCOUT_STATE_DIR="$1" SCOUT_LOCK_HELD=0 bash -c \
    'SCRIPT_NAME=lock-holder; source "$1"; take_lock; : >"$2"; exec sleep 300' _ "$OPS/lib/common.sh" "$ready" &
  LOCK_HOLDER=$!
  for i in $(seq 1 50); do
    if [[ -e "$ready" ]]; then
      mv "$ready" "$ready.done"
      return 0
    fi
    sleep 0.1
  done
  fail "The lock holder did not get the lock."
}

try_lock_in() {
  # Try to take the ops lock in the state folder $1 in a new process. Return the result of take_lock.
  SCOUT_STATE_DIR="$1" SCOUT_LOCK_HELD=0 bash -c 'SCRIPT_NAME=lock-test; source "$1"; take_lock' _ "$OPS/lib/common.sh"
}

check_lock() {
  # S6. One ops script at a time. A SIGKILL, a power loss or a reboot must not leave a lock that blocks backup.sh.
  local dir="$WORK/lock-test"
  mkdir -p "$dir"
  start_lock_holder "$dir"
  if try_lock_in "$dir" 2>/dev/null; then
    fail "S6: a second script got the lock while another script held it."
  fi
  kill -9 "$LOCK_HOLDER"
  wait "$LOCK_HOLDER" 2>/dev/null || true
  try_lock_in "$dir" 2>/dev/null || fail "S6: the lock of a killed process blocks the next script."
  try_lock_in "$dir" 2>/dev/null || fail "S6: the lock of a script that ended blocks the next script."
  if command -v flock >/dev/null 2>&1; then
    # The flock path: an owner file from an earlier boot must not block.
    printf '%s old-boot-id backup\n' "$$" >"$dir/ops.lock"
    try_lock_in "$dir" 2>/dev/null || fail "S6: an old owner file blocks the lock."
  else
    # The mkdir path: a lock folder from an earlier boot must not block, also if its process ID runs now.
    mkdir "$dir/ops.lock"
    printf '%s old-boot-id backup\n' "$$" >"$dir/ops.lock/owner"
    try_lock_in "$dir" 2>/dev/null || fail "S6: a lock folder from an earlier boot blocks the lock."
  fi
  pass "S6: only one ops script holds the lock. The lock of a killed process does not block ($(command -v flock >/dev/null && echo flock || echo mkdir))."
}

# ---------------------------------------------------------------- runtime test
REG_PORT="${OPS_REG_PORT:-55418}"
REG_NAME="reg-$CI_TAG"
S3_NAME="s3-$CI_TAG"
NET_NAME="net-$CI_TAG"
PROJECT="scoutv2-$CI_TAG"
REG="127.0.0.1:$REG_PORT"
TEST_IMAGES=()

cleanup() {
  set +e
  if [[ -n "${SCOUT_COMPOSE_PROJECT:-}" ]]; then
    SCOUT_APP_IMAGE=placeholder docker compose -p "$PROJECT" -f "$OPS/compose.yml" -f "$OPS/tests/compose.test.yml" \
      --profile tools down -v --remove-orphans >/dev/null 2>&1
  fi
  docker rm -f -v "$REG_NAME" "$S3_NAME" >/dev/null 2>&1
  docker network rm "$NET_NAME" >/dev/null 2>&1
  for img in "${TEST_IMAGES[@]}"; do docker rmi -f "$img" >/dev/null 2>&1; done
  # The rclone container writes files as root. Remove them with a container.
  docker run --rm -v "$WORK:/w" --entrypoint sh "$RCLONE_IMAGE" -c 'rm -rf /w/* /w/.[!.]*' >/dev/null 2>&1
  rm -rf "$WORK"
}

setup_runtime() {
  trap cleanup EXIT
  docker network create "$NET_NAME" >/dev/null

  local app_image="${OPS_TEST_IMAGE:-}"
  if [[ -z "$app_image" ]]; then
    app_image="scout-app:$CI_TAG"
    log "Build the app image $app_image."
    docker build -q --target app -t "$app_image" "$SCOUT_DIR" >/dev/null
    TEST_IMAGES+=("$app_image")
  fi

  log "Start the local registry on $REG and the S3 mock $S3_NAME."
  # Make the folders before docker run. On Linux, docker makes a missing bind-mount folder as root.
  mkdir -p "$WORK/s3/scout-backups" "$WORK/img" "$WORK/tmp"
  docker run -d --name "$REG_NAME" -p "$REG:5000" "$REGISTRY_IMAGE" >/dev/null
  docker run -d --name "$S3_NAME" --network "$NET_NAME" --user "$(id -u):$(id -g)" -e HOME=/tmp \
    -v "$WORK/s3:/data" "$RCLONE_IMAGE" \
    serve s3 --auth-key test-access,test-secret --addr :8080 /data >/dev/null
  local i
  for i in $(seq 1 30); do
    curl -fsS "http://$REG/v2/" >/dev/null 2>&1 && break
    sleep 1
  done

  # Test releases. v2 adds a good migration. v3 adds a failing migration. v4 has a health check that fails.
  printf -- '-- migrate:up\nSELECT 1;\n-- migrate:down\nSELECT 1;\n' >"$WORK/img/9001_ops_test_ok.sql"
  printf -- '-- migrate:up\nSELECT 1 / 0;\n-- migrate:down\nSELECT 1;\n' >"$WORK/img/9002_ops_test_bad.sql"
  docker tag "$app_image" "$REG/scout-app:v1"
  docker build -q -t "$REG/scout-app:v2" -f - "$WORK/img" >/dev/null <<EOF
FROM $app_image
COPY 9001_ops_test_ok.sql /opt/scout/db/migrations/
LABEL scout.ops-test=v2
EOF
  docker build -q -t "$REG/scout-app:v3" -f - "$WORK/img" >/dev/null <<EOF
FROM $REG/scout-app:v2
COPY 9002_ops_test_bad.sql /opt/scout/db/migrations/
EOF
  docker build -q -t "$REG/scout-app:v4" -f - "$WORK/img" >/dev/null <<EOF
FROM $REG/scout-app:v2
LABEL scout.ops-test=v4
HEALTHCHECK --interval=2s --timeout=2s --start-period=0s --retries=2 CMD ["false"]
EOF
  local v
  for v in v1 v2 v3 v4; do
    TEST_IMAGES+=("$REG/scout-app:$v")
    docker push -q "$REG/scout-app:$v" >/dev/null
  done
  REF_V1="$(digest_ref v1)"
  REF_V2="$(digest_ref v2)"
  REF_V3="$(digest_ref v3)"
  REF_V4="$(digest_ref v4)"
  TEST_IMAGES+=("$REF_V1" "$REF_V2" "$REF_V3" "$REF_V4")

  # Test env files. Each value is a random test value. No real secret is used.
  local env="$WORK/env" pw_super pw_owner pw_app
  mkdir -p "$env" "$WORK/secrets" "$WORK/state" "$WORK/backups" "$WORK/tiles"
  pw_super="t$(openssl rand -hex 12)"
  pw_owner="t$(openssl rand -hex 12)"
  pw_app="t$(openssl rand -hex 12)"
  printf 'POSTGRES_PASSWORD=%s\nPOSTGRES_DB=scoutguide\n' "$pw_super" >"$env/db.env"
  printf 'DATABASE_URL=postgres://scout_owner:%s@db:5432/scoutguide?sslmode=disable\n' "$pw_owner" >"$env/migrate.env"
  {
    echo "SCOUT_SESSION_KEY=$(openssl rand -base64 32)"
    echo "SCOUT_SECRET_STORE_KEY=$(openssl rand -base64 32)"
    echo "SCOUT_AI_KEY_STORE_KEY=$(openssl rand -base64 32)"
    echo "SCOUT_DB_APP_PASSWORD=$pw_app"
    echo "SCOUT_DB_EXPLORER_PASSWORD=t$(openssl rand -hex 12)"
    echo "SCOUT_DB_READONLY_PASSWORD=t$(openssl rand -hex 12)"
    echo "SCOUT_TUNNEL=off"
  } >"$env/app.env"
  : >"$env/worker.env"
  : >"$env/mail.env"
  openssl rand -base64 48 >"$WORK/secrets/backup_passphrase"
  echo "test-only" >"$WORK/secrets/test_secret"
  chmod 600 "$env"/* "$WORK/secrets"/*
  PW_OWNER="$pw_owner"
  PW_APP="$pw_app"

  export SCOUT_HOST_ENV="$WORK/none.env"
  export SCOUT_COMPOSE_PROJECT="$PROJECT"
  export SCOUT_COMPOSE_OVERRIDE="$OPS/tests/compose.test.yml"
  export SCOUT_ENV_DIR="$env"
  export SCOUT_STATE_DIR="$WORK/state"
  export SCOUT_SECRETS_DIR="$WORK/secrets"
  export SCOUT_TILES_DIR="$WORK/tiles"
  export SCOUT_BACKUP_DIR="$WORK/backups"
  export SCOUT_BACKUP_REMOTE="mock:scout-backups/scout"
  export SCOUT_BACKUP_REMOTE_TARGET="s3_mock"
  export SCOUT_BRIDGE_PREFIX="t${CI_TAG: -6}"
  export SCOUT_HEALTH_TIMEOUT=120
  export RCLONE="$OPS/tests/rclone-docker.sh"
  export OPS_TEST_NET="$NET_NAME" OPS_TEST_WORK="$WORK" OPS_TEST_S3="$S3_NAME"
  export TMPDIR="$WORK/tmp"
}

digest_ref() {
  docker inspect -f '{{range .RepoDigests}}{{println .}}{{end}}' "$REG/scout-app:$1" | grep -F "$REG/scout-app@" | head -1
}

# Helpers that use the host scripts' library.
ops_lib() {
  # shellcheck source=../lib/common.sh
  source "$OPS/lib/common.sh"
  load_host_env
}

sql() {
  # Run SQL as the test superuser in scoutguide. Print the result without alignment.
  docker exec -i "$(dc ps -q db)" psql -X -q -At -v ON_ERROR_STOP=1 -U postgres -d scoutguide "$@"
}

app_state() {
  # Print: container id, image, health, restart count.
  local id
  id="$(dc ps -q app | head -1)"
  [[ -n "$id" ]] || { echo "none"; return; }
  docker inspect -f '{{.Id}} {{.Config.Image}} {{if .State.Health}}{{.State.Health.Status}}{{end}} {{.RestartCount}}' "$id"
}

release_now() { sed -n 's/^SCOUT_APP_IMAGE=//p' "$SCOUT_STATE_DIR/release.env"; }

run_runtime() {
  setup_runtime
  ops_lib
  # common.sh owns the EXIT trap now. Register the test cleanup with it.
  on_exit cleanup

  log "Bootstrap the empty test database as the superuser (the cutover runbook does this on the server)."
  dc up -d db >/dev/null
  wait_healthy db 300 || fail "The test db did not become healthy."
  sql <"$SCOUT_DIR/db/migrations/0001_p0_03_roles.sql" >/dev/null
  sql -c "ALTER ROLE scout_owner LOGIN PASSWORD '$PW_OWNER'; ALTER ROLE scout_app LOGIN PASSWORD '$PW_APP';" >/dev/null

  # R1 ---------------------------------------------------------------
  log "R1: first deploy of v1."
  "$OPS/deploy.sh" "$REF_V1" || fail "R1: deploy.sh failed on v1."
  [[ "$(release_now)" == "$REF_V1" ]] || fail "R1: the release file does not name v1."
  read -r _ img health restarts <<<"$(app_state)"
  [[ "$img" == "$REF_V1" && "$health" == "healthy" && "$restarts" == "0" ]] ||
    fail "R1: the app is not v1 and healthy ($img $health $restarts)."
  local n_files n_applied
  n_files="$(find "$SCOUT_DIR/db/migrations" -name '*.sql' | wc -l | tr -d ' ')"
  n_applied="$(sql -c 'SELECT count(*) FROM public.schema_migrations')"
  [[ "$n_applied" == "$n_files" ]] || fail "R1: $n_applied migrations applied, $n_files files exist."
  [[ -n "$(list_predeploy)" ]] || fail "R1: deploy.sh made no pre-deploy dump."
  [[ -z "$(docker ps -a -q --filter "label=com.docker.compose.project=$PROJECT" --filter label=com.docker.compose.service=migrate)" ]] ||
    fail "R1: a migrate container remains."
  check_portal_names app || fail "R1: E-4 failed in app."
  check_no_host_port || fail "R1: a container publishes a host port."
  pass "R1: deploy v1: dump, pull by digest, $n_applied migrations one time, app healthy, E-4, no host port."

  log "R1: deploy of v2 with one new migration."
  "$OPS/deploy.sh" "$REF_V2" || fail "R1: deploy.sh failed on v2."
  [[ "$(sql -c "SELECT count(*) FROM public.schema_migrations WHERE version = '9001'")" == "1" ]] ||
    fail "R1: the migration 9001 is not applied one time."
  [[ "$(sed -n 's/^SCOUT_APP_IMAGE=//p' "$SCOUT_STATE_DIR/release.previous.env")" == "$REF_V1" ]] ||
    fail "R1: release.previous.env does not name v1."
  [[ "$(sql -c "SELECT count(*) FROM ops.backup_log WHERE kind = 'dump' AND target = 'local' AND outcome = 'ok'")" -ge 1 ]] ||
    fail "R1: the pre-deploy dump wrote no ops.backup_log row."
  pass "R1: deploy v2: the new migration ran one time. The previous release is recorded."

  # R2 ---------------------------------------------------------------
  log "R2: deploy of v3 with a failing migration."
  local before after
  before="$(app_state)"
  if "$OPS/deploy.sh" "$REF_V3"; then fail "R2: deploy.sh accepted a failing migration."; fi
  sleep 10
  after="$(app_state)"
  [[ "$before" == "$after" ]] || fail "R2: the app changed after the failed migration ($before -> $after)."
  read -r _ img health restarts <<<"$after"
  [[ "$img" == "$REF_V2" && "$health" == "healthy" && "$restarts" == "0" ]] ||
    fail "R2: the old version does not run healthy ($after)."
  [[ "$(release_now)" == "$REF_V2" ]] || fail "R2: the release file changed."
  [[ "$(sql -c "SELECT count(*) FROM public.schema_migrations WHERE version = '9002'")" == "0" ]] ||
    fail "R2: the failing migration is recorded."
  [[ -z "$(docker ps -a -q --filter "label=com.docker.compose.project=$PROJECT" --filter label=com.docker.compose.service=migrate)" ]] ||
    fail "R2: a migrate container remains (restart loop risk)."
  [[ -z "$(docker ps -a -q --filter "label=com.docker.compose.project=$PROJECT" --filter status=restarting)" ]] ||
    fail "R2: a container restarts."
  pass "R2: a failing migration leaves the old version running, healthy, with 0 restarts."

  # R3 ---------------------------------------------------------------
  log "R3: deploy of v4 with a failing health check."
  if "$OPS/deploy.sh" "$REF_V4"; then fail "R3: deploy.sh accepted an unhealthy app."; fi
  read -r _ img health restarts <<<"$(app_state)"
  [[ "$img" == "$REF_V2" && "$health" == "healthy" && "$(release_now)" == "$REF_V2" ]] ||
    fail "R3: the automatic rollback to v2 did not work ($img $health)."
  pass "R3: an unhealthy release causes an automatic rollback to the old release."

  "$OPS/rollback.sh" "$REF_V1" || fail "R3: rollback.sh to v1 failed."
  read -r _ img health restarts <<<"$(app_state)"
  [[ "$img" == "$REF_V1" && "$health" == "healthy" ]] || fail "R3: the app is not v1 after rollback.sh."
  "$OPS/rollback.sh" || fail "R3: rollback.sh to the previous release failed."
  read -r _ img health restarts <<<"$(app_state)"
  [[ "$img" == "$REF_V2" && "$health" == "healthy" ]] || fail "R3: the app is not v2 after rollback.sh."
  pass "R3: rollback.sh switches to a given release and back to the previous release."

  # R4 ---------------------------------------------------------------
  log "R4: nightly backup to the local folder and the S3 mock."
  sql -c "CREATE TABLE public.ops_test_rows AS SELECT g AS id FROM generate_series(1, 5000) g;" >/dev/null
  "$RCLONE" mkdir mock:scout-backups
  "$OPS/backup/backup.sh" || fail "R4: backup.sh failed."
  local stamp set_base f
  stamp="$(list_daily | head -1)"
  [[ -n "$stamp" ]] || fail "R4: no complete set in the local folder."
  set_base="$SCOUT_BACKUP_DIR/daily/scout-$stamp"
  for f in dump.enc globals.sql.enc config.tar.enc manifest; do
    [[ -s "$set_base.$f" ]] || fail "R4: the file scout-$stamp.$f is missing."
  done
  for f in dump.enc globals.sql.enc config.tar.enc; do
    [[ "$(head -c 8 "$set_base.$f")" == "Salted__" ]] || fail "R4: scout-$stamp.$f is not an openssl encrypted file."
  done
  if grep -aq PGDMP "$set_base.dump.enc" || grep -aq 'CREATE ROLE' "$set_base.globals.sql.enc" ||
    grep -aq 'test-only' "$set_base.config.tar.enc"; then
    fail "R4: an encrypted file holds plain text."
  fi
  grep -q '"public.ops_test_rows": 5000' "$set_base.manifest" || fail "R4: the manifest has no row count for the test table."
  local remote_files
  remote_files="$("$RCLONE" lsf mock:scout-backups/scout/daily/ | grep -c "scout-$stamp\." || true)"
  [[ "$remote_files" == "4" ]] || fail "R4: the S3 mock holds $remote_files files of the set, not 4."
  local sum
  sum="$(openssl dgst -sha256 -r "$set_base.dump.enc" | cut -d' ' -f1)"
  [[ "$(sql -c "SELECT count(*) FROM ops.backup_log WHERE kind = 'dump' AND target = 'local' AND outcome = 'ok' AND sha256 = '$sum' AND row_counts IS NOT NULL")" == "1" ]] ||
    fail "R4: ops.backup_log has no ok row for the local dump."
  [[ "$(sql -c "SELECT count(*) FROM ops.backup_log WHERE kind = 'dump' AND target = 's3_mock' AND outcome = 'ok' AND sha256 = '$sum'")" == "1" ]] ||
    fail "R4: ops.backup_log has no ok row for the S3 mock copy."
  [[ "$(sql -c "SELECT count(*) FROM ops.backup_log WHERE kind = 'prune' AND outcome = 'ok'")" -ge 2 ]] ||
    fail "R4: ops.backup_log has no prune rows."
  [[ "$(sql -c "SELECT count(*) FROM ops.backup_log WHERE outcome IS NULL")" == "0" ]] ||
    fail "R4: ops.backup_log has a row with no outcome."
  pass "R4: backup.sh wrote an encrypted set to the local folder and the S3 mock, and ops.backup_log rows."

  log "R4: backup.sh with no lock."
  start_lock_holder "$SCOUT_STATE_DIR"
  if "$OPS/backup/backup.sh" --local-only 2>/dev/null; then
    fail "R4: backup.sh ran while another script held the lock."
  fi
  kill -9 "$LOCK_HOLDER"
  wait "$LOCK_HOLDER" 2>/dev/null || true
  [[ "$(sql -c "SELECT count(*) FROM ops.backup_log WHERE kind = 'dump' AND target = 'local' AND outcome = 'error' AND finished_at IS NOT NULL AND error LIKE 'No lock.%'")" == "1" ]] ||
    fail "R4: backup.sh with no lock wrote no ops.backup_log error row."
  pass "R4: backup.sh with no lock stops and writes an ops.backup_log error row."

  # R5 ---------------------------------------------------------------
  log "R5: restore tests."
  "$OPS/backup/restore-test.sh" || fail "R5: restore-test.sh failed on the local set."
  "$OPS/backup/restore-test.sh" --from-remote || fail "R5: restore-test.sh --from-remote failed."
  [[ "$(sql -c "SELECT count(*) FROM ops.backup_log WHERE kind = 'restore_test' AND target = 'scratch' AND outcome = 'ok' AND (row_counts->>'public.ops_test_rows')::int = 5000")" == "2" ]] ||
    fail "R5: ops.backup_log has no two ok restore_test rows with equal counts."

  mkdir -p "$WORK/bad1" "$WORK/bad2"
  cp "$set_base".* "$WORK/bad1/"
  cp "$set_base".* "$WORK/bad2/"
  printf 'X' | dd of="$WORK/bad1/scout-$stamp.dump.enc" bs=1 seek=100 conv=notrunc 2>/dev/null
  if "$OPS/backup/restore-test.sh" --set "$WORK/bad1/scout-$stamp.manifest" 2>/dev/null; then
    fail "R5: restore-test.sh accepted a changed dump file."
  fi
  sed -i.bak 's/"public.ops_test_rows": 5000/"public.ops_test_rows": 4999/' "$WORK/bad2/scout-$stamp.manifest"
  if "$OPS/backup/restore-test.sh" --set "$WORK/bad2/scout-$stamp.manifest" 2>/dev/null; then
    fail "R5: restore-test.sh accepted a row count that differs."
  fi
  [[ "$(sql -c "SELECT count(*) FROM ops.backup_log WHERE kind = 'restore_test' AND outcome = 'error'")" == "2" ]] ||
    fail "R5: the failed restore tests wrote no error rows."
  [[ -z "$(docker ps -a -q --filter name=scout-restore-test-)" ]] || fail "R5: a scratch container remains."
  # The data volume of the scratch container holds a plain copy of the database. It must not remain.
  [[ -z "$(docker volume ls -q --filter name=scout-restore-test-)" ]] || fail "R5: a scratch data volume remains."
  grep -q -- '-v "\$scratch-data:/var/lib/postgresql/data"' "$OPS/backup/restore-test.sh" ||
    fail "R5: restore-test.sh does not mount the named scratch volume on the data folder. An anonymous volume can remain."
  pass "R5: restore-test.sh gives equal row counts. A changed file or a different count fails."

  # R6 ---------------------------------------------------------------
  log "R6: retention of 7 daily, 4 weekly and 6 monthly sets (400 days of sets)."
  local ret="$WORK/ret" day
  mkdir -p "$ret/daily" "$ret/predeploy"
  for day in $(python3 -c 'import datetime as d
t=d.date.today()
print(" ".join((t-d.timedelta(days=i)).strftime("%Y%m%d") for i in range(400)))'); do
    : >"$ret/daily/scout-${day}T020000Z.manifest"
    : >"$ret/daily/scout-${day}T020000Z.dump.enc"
  done
  for day in 1 2 3 4 5 6 7 8; do : >"$ret/predeploy/scout-2026010${day}T120000Z.manifest"; done
  "$RCLONE" copy "$ret/daily" mock:scout-backups/ret/daily/
  SCOUT_BACKUP_DIR="$ret" SCOUT_BACKUP_REMOTE="mock:scout-backups/ret" "$OPS/backup/backup.sh" --prune-only ||
    fail "R6: backup.sh --prune-only failed."
  local kept_local kept_remote expected
  kept_local="$(find "$ret/daily" -name '*.manifest' | sed 's/.*scout-\(.*\)\.manifest/\1/' | sort | tr '\n' ' ')"
  kept_remote="$("$RCLONE" lsf mock:scout-backups/ret/daily/ | sed -n 's/^scout-\(.*\)\.manifest$/\1/p' | sort | tr '\n' ' ')"
  expected="$(python3 - <<'PY'
import datetime as d
t = d.date.today()
days = [t - d.timedelta(days=i) for i in range(400)]
keep, wk, mo = set(days[:7]), [], []
for x in days:
    w = x.isocalendar()[:2]
    if w not in [k for k, _ in wk]:
        wk.append((w, x))
    m = (x.year, x.month)
    if m not in [k for k, _ in mo]:
        mo.append((m, x))
keep |= {x for _, x in wk[:4]} | {x for _, x in mo[:6]}
print(" ".join(sorted(x.strftime("%Y%m%d") + "T020000Z" for x in keep)) + " ")
PY
)"
  [[ "$kept_local" == "$expected" ]] || fail "R6: local sets kept: $kept_local. Expected: $expected"
  [[ "$kept_remote" == "$expected" ]] || fail "R6: remote sets kept: $kept_remote. Expected: $expected"
  [[ "$(find "$ret/daily" -name '*.dump.enc' | wc -l | tr -d ' ')" == "$(wc -w <<<"$expected" | tr -d ' ')" ]] ||
    fail "R6: the prune left files of a removed set."
  [[ "$(find "$ret/predeploy" -name '*.manifest' | wc -l | tr -d ' ')" == "5" ]] || fail "R6: predeploy does not keep 5 sets."
  pass "R6: retention keeps $(wc -w <<<"$expected" | tr -d ' ') sets (7 daily, 4 weekly, 6 monthly) in the local folder and on the remote."
}

list_daily() { find "$SCOUT_BACKUP_DIR/daily" -name 'scout-*.manifest' | sed 's/.*scout-\(.*\)\.manifest/\1/' | sort -r; }
list_predeploy() { find "$SCOUT_BACKUP_DIR/predeploy" -name 'scout-*.manifest' 2>/dev/null; }

check_env_templates
check_compose_static
check_lock
if [[ "${1:-}" == "--static" ]]; then
  log "The static ops checks passed."
  exit 0
fi
run_runtime
log "The ops job passed."
