#!/usr/bin/env bash
# Web checks: install from lockfile, eslint, HTML rule self-test, web unit tests + WCAG contrast,
# portal link rule self-test, svelte-check, and static PWA build.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"
cd "$REPO_DIR/web"
npm ci --no-audit --no-fund
log "eslint"
npm run lint
"$REPO_DIR/ops/ci/web-html-rule.sh"
"$REPO_DIR/ops/ci/web-unit.sh"
"$REPO_DIR/ops/ci/web-link-rule.sh"
log "svelte-check"
npm run check
log "vite build"
npm run build
log "Web checks passed."
