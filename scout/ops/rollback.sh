#!/usr/bin/env bash
# Go back to the previous app release (judge must_fix: deploy and rollback).
#
# Usage:
#   rollback.sh                          Start the release in state/release.previous.env.
#   rollback.sh <image>@sha256:<digest>  Start this release.
#
# The script does not change the database. It runs no migration and no "migrate down".
# The migrations are additive (expand first, remove later), so an older app runs on a newer schema.
# If the database itself must go back, restore the pre-deploy dump. scout/ops/runbooks/deploy.md gives the steps.
set -euo pipefail
SCRIPT_NAME="rollback"
# shellcheck source=lib/common.sh
source "$(dirname "$0")/lib/common.sh"
load_host_env

release="$SCOUT_STATE_DIR/release.env"
previous="$SCOUT_STATE_DIR/release.previous.env"
target="${1:-}"
if [[ -z "$target" ]]; then
  [[ -f "$previous" ]] || die "No previous release is recorded in $previous. Give the image as an argument."
  target="$(sed -n 's/^SCOUT_APP_IMAGE=//p' "$previous" | tail -1)"
fi
[[ "$target" =~ ^[a-z0-9]([a-z0-9._:/-]*[a-z0-9])?@sha256:[0-9a-f]{64}$ ]] ||
  die "The target release must be <name>@sha256:<64 hex digits>. Got '${target:-nothing}'."

take_lock
current=""
[[ -f "$release" ]] && current="$(sed -n 's/^SCOUT_APP_IMAGE=//p' "$release" | tail -1)"
[[ "$current" != "$target" ]] || die "The release $target is the current release already."

log "Pull $target if it is not on the host."
docker image inspect "$target" >/dev/null 2>&1 || docker pull -q "$target" >/dev/null ||
  die "docker pull failed for $target."

printf 'SCOUT_APP_IMAGE=%s\n' "$target" >"$release.tmp"
mv "$release.tmp" "$release"
if [[ -n "$current" ]]; then
  printf 'SCOUT_APP_IMAGE=%s\n' "$current" >"$previous.tmp"
  mv "$previous.tmp" "$previous"
fi
printf '%s rollback %s (from %s)\n' "$(ts)" "$target" "${current:-none}" >>"$SCOUT_STATE_DIR/deploy.log"

log "Start the app with $target."
SCOUT_APP_IMAGE="$target" dc up -d --no-deps app
if ! wait_healthy app "$SCOUT_HEALTH_TIMEOUT"; then
  dc logs --tail 50 app >&2 || true
  die "Rollback FAILED. The app with $target is not healthy. Read scout/ops/runbooks/deploy.md, section 'Rollback'."
fi
check_portal_names app || die "E-4 failed after the rollback."
if worker_profile_on; then
  log "Start the worker with $target (COMPOSE_PROFILES has worker)."
  ensure_agent_trigger_files
  SCOUT_APP_IMAGE="$target" dc up -d --no-deps worker
  if ! wait_healthy worker "$SCOUT_HEALTH_TIMEOUT"; then
    dc logs --tail 50 worker >&2 || true
    dc stop worker || true
    die "The app runs $target, but the worker is not healthy. The worker is stopped. Read scout/ops/runbooks/worker.md."
  fi
fi
log "Rollback done. The release is $target. The previous release file now names $current."
latest_dump="$(find "$SCOUT_BACKUP_DIR/predeploy" -maxdepth 1 -name 'scout-*.manifest' 2>/dev/null | sort -r | head -1 || true)"
[[ -n "$latest_dump" ]] && log "The newest pre-deploy dump is ${latest_dump%.manifest}.*"
exit 0
