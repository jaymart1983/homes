#!/usr/bin/env bash
# Web unit tests: Node runs each scout/web/unit/**/*.test.ts file with type stripping.
# The tests send no request. They need no browser.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"
cd "$SCOUT_DIR/web"
log "web unit tests"
node --import ./unit/register.mjs --test 'unit/**/*.test.ts'
log "Web unit tests passed."
