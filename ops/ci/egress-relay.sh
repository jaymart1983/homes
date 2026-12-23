#!/usr/bin/env bash
# Relay Worker checks: verify no .dev.vars file exists and run mocked-fetch Node tests.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

WORKER_DIR="$REPO_DIR/ops/cloudflare/scout-egress"

if [[ -e "$WORKER_DIR/.dev.vars" ]]; then
  fail "$WORKER_DIR/.dev.vars exists. A local run needs it. Remove the file."
fi
log "No .dev.vars file in the relay Worker folder."

command -v node >/dev/null || fail "Node is not installed."
log "Relay Worker tests with a mocked fetch (node $(node --version))"
(cd "$WORKER_DIR" && node --test --test-reporter=dot test/*.test.js)
log "The relay Worker tests passed."
