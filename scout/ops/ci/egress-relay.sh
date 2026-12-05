#!/usr/bin/env bash
# Relay Worker checks (optional part OPT-RELAY, PLAN.md section 13.9).
#   1. No .dev.vars file in the Worker folder. A local run needs it. A local run sends each request
#      with the home IP address. scout/ops/ci/img-proxy.sh checks the full repository for a plain
#      local "wrangler dev" (E-14). That check covers this Worker too.
#   2. The Worker tests with a mocked fetch (node --test). The tests send no request.
#   3. The Python unit tests of the relay route (scout/tests/egress/test_relay_unit.py). They need no database.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

WORKER_DIR="$SCOUT_DIR/ops/cloudflare/scout-egress"

if [[ -e "$WORKER_DIR/.dev.vars" ]]; then
  fail "$WORKER_DIR/.dev.vars exists. A local run needs it. Remove the file."
fi
log "No .dev.vars file in the relay Worker folder."

command -v node >/dev/null || fail "Node is not installed."
log "Relay Worker tests with a mocked fetch (node $(node --version))"
(cd "$WORKER_DIR" && node --test --test-reporter=dot test/*.test.js)
log "The relay Worker tests passed."

if command -v uv >/dev/null; then
  log "Python tests of the relay route"
  (cd "$SCOUT_DIR" && uv sync --locked >/dev/null && uv run --locked pytest -q tests/egress/test_relay_unit.py)
  log "The relay route tests passed."
else
  log "uv is not installed. The Python job (python.sh) runs the relay route tests."
fi
