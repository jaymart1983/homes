#!/usr/bin/env bash
# Web checks: install from the lock file, eslint, HTML rule self-test, web unit tests, portal link rule self-test, svelte-check, build.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"
cd "$SCOUT_DIR/web"
npm ci --no-audit --no-fund
log "eslint"
npm run lint
"$SCOUT_DIR/ops/ci/web-html-rule.sh"
"$SCOUT_DIR/ops/ci/web-unit.sh"
"$SCOUT_DIR/ops/ci/web-link-rule.sh"
log "svelte-check"
npm run check
log "vite build"
npm run build
log "Web checks passed."
