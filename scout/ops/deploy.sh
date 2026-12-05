#!/usr/bin/env bash
# Deploy one app image to the Unraid server (judge must_fix: deploy and rollback).
#
# Usage: deploy.sh <image>@sha256:<digest>
# Example: deploy.sh ghcr.io/jaymart1983/scout-app@sha256:0123...
#
# Steps:
#   1. Pull the image by digest. A tag is not accepted.
#   2. Start db if it does not run. Make an encrypted dump (backup.sh --predeploy).
#   3. Run the migrations one time with the new image (service "migrate", scout_owner credential).
#      If a migration fails, the script stops here. The old app version continues to run.
#      The migrate container has restart "no", and the app does not run migrations at start. Thus no restart loop.
#   4. Record the old release in state/release.previous.env. Write the new release in state/release.env.
#   5. Start the new app container. Wait until its health check passes.
#      If the new app does not become healthy, the script starts the old release again (automatic rollback).
#   5b. If COMPOSE_PROFILES has "worker" (host.env), start the worker with the new release and wait for its health check.
#   6. Check E-4 (portal names resolve to 0.0.0.0) in the app and check that no container publishes a host port.
#
# The image build runs in GitHub Actions, not on the Unraid host. The host only pulls.
set -euo pipefail
SCRIPT_NAME="deploy"
# shellcheck source=lib/common.sh
source "$(dirname "$0")/lib/common.sh"
load_host_env

ref="${1:-}"
[[ "$ref" =~ ^[a-z0-9]([a-z0-9._:/-]*[a-z0-9])?@sha256:[0-9a-f]{64}$ ]] ||
  die "Give the image as <name>@sha256:<64 hex digits>. A tag is not accepted. Got '${ref:-nothing}'."

take_lock
release="$SCOUT_STATE_DIR/release.env"
previous="$SCOUT_STATE_DIR/release.previous.env"
old_ref=""
if [[ -f "$release" ]]; then
  old_ref="$(sed -n 's/^SCOUT_APP_IMAGE=//p' "$release" | tail -1)"
fi
if [[ "$old_ref" == "$ref" ]]; then
  log "The release $ref is the current release. The script runs the steps again."
fi

log "Step 1: pull $ref."
docker pull -q "$ref" >/dev/null || die "docker pull failed for $ref. Check registry access (docker login ghcr.io for a private GHCR package)."

log "Step 2: start db if it does not run, then make a pre-deploy dump."
SCOUT_APP_IMAGE="${old_ref:-$ref}" dc up -d --no-recreate db
wait_healthy db 300 || die "The db service is not healthy. The script changes nothing."
dump_set="$(SCOUT_LOCK_HELD=1 "$OPS_DIR/backup/backup.sh" --predeploy | tail -1)" ||
  die "The pre-deploy dump failed. The script changes nothing."
log "Pre-deploy dump: $dump_set"

log "Step 3: run the migrations one time with the new image."
if ! SCOUT_APP_IMAGE="$ref" dc --profile tools run --rm --no-deps migrate; then
  log "The migration failed. The app was not changed. The old release continues to run: ${old_ref:-none}."
  log "Read the dbmate output above. Each migration runs in its own transaction. The failed migration left no change."
  log "Migrations before the failed one in this run stay applied. They must be additive, so the old app still works."
  log "The pre-deploy dump is $dump_set. Read scout/ops/runbooks/deploy.md, section 'A migration fails'."
  die "Deploy stopped at the migrate step."
fi

log "Step 4: record the releases."
if [[ -n "$old_ref" && "$old_ref" != "$ref" ]]; then
  printf 'SCOUT_APP_IMAGE=%s\n' "$old_ref" >"$previous.tmp"
  mv "$previous.tmp" "$previous"
fi
printf 'SCOUT_APP_IMAGE=%s\n' "$ref" >"$release.tmp"
mv "$release.tmp" "$release"
printf '%s deploy %s dump=%s\n' "$(ts)" "$ref" "$dump_set" >>"$SCOUT_STATE_DIR/deploy.log"

log "Step 5: start the new app container and wait for the health check (limit $SCOUT_HEALTH_TIMEOUT seconds)."
SCOUT_APP_IMAGE="$ref" dc up -d --no-deps app
if ! wait_healthy app "$SCOUT_HEALTH_TIMEOUT"; then
  dc logs --tail 50 app >&2 || true
  if [[ -n "$old_ref" && "$old_ref" != "$ref" ]]; then
    log "The new app is not healthy. Start the old release $old_ref again."
    printf 'SCOUT_APP_IMAGE=%s\n' "$old_ref" >"$release.tmp"
    mv "$release.tmp" "$release"
    rm -f "$previous"
    printf '%s auto-rollback %s\n' "$(ts)" "$old_ref" >>"$SCOUT_STATE_DIR/deploy.log"
    SCOUT_APP_IMAGE="$old_ref" dc up -d --no-deps app
    if wait_healthy app "$SCOUT_HEALTH_TIMEOUT"; then
      die "Deploy FAILED. The old release runs again and is healthy. The migrations of the new release stay applied."
    fi
    die "Deploy FAILED and the old release is not healthy. Read scout/ops/runbooks/deploy.md, section 'Rollback'."
  fi
  log "No old release exists. Stop the app, so that it does not restart in a loop."
  dc stop app || true
  die "Deploy FAILED. The first release is not healthy."
fi

if worker_profile_on; then
  log "Step 5b: start the worker with the new release (COMPOSE_PROFILES has worker)."
  ensure_agent_trigger_files
  SCOUT_APP_IMAGE="$ref" dc up -d --no-deps worker
  if ! wait_healthy worker "$SCOUT_HEALTH_TIMEOUT"; then
    dc logs --tail 50 worker >&2 || true
    dc stop worker || true
    die "The app runs the new release, but the worker is not healthy. The worker is stopped. Read scout/ops/runbooks/worker.md."
  fi
  check_portal_names worker || die "E-4 failed in the worker. Stop and read scout/ops/runbooks/worker.md."
fi

log "Step 6: check E-4 and the host ports."
check_portal_names app || die "E-4 failed. Stop and read scout/ops/runbooks/deploy.md."
check_no_host_port || die "A container publishes a host port. Stop and read scout/ops/runbooks/deploy.md."

log "Deploy done. The release is $ref."
