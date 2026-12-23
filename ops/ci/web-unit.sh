#!/usr/bin/env bash
# Web unit tests: Node runs web/unit/**/*.test.ts (with type stripping) plus WCAG contrast tests.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"
cd "$REPO_DIR/web"
log "web unit tests"
node --import ./unit/register.mjs --test 'unit/**/*.test.ts'
log "CSS token WCAG AA contrast tests"
node --test unit/theme/tokens-contrast.test.mjs
log "Web unit tests passed."
