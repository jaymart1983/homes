#!/usr/bin/env bash
# Photo Worker checks (PLAN.md row L10).
#   1. E-14: no script, config or workflow file runs the photo Worker with a plain local wrangler dev.
#      Only "wrangler deploy" or a dev run with --remote is allowed. A local run fetches photos from the
#      image host with the home IP address.
#   2. The Worker tests with a mock origin (node --test). The tests replace fetch. They send no request.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

WORKER_DIR="$SCOUT_DIR/ops/cloudflare/img-proxy"

check_e14() {
  local hits pattern
  # The pattern is in two parts, so that this script does not match itself.
  pattern='wrangler[[:space:]]+'"dev"'([[:space:]]|$|")'
  hits="$(
    cd "$REPO_DIR" && grep -rEnI "$pattern" \
      --include='*.sh' --include='*.json' --include='*.toml' --include='*.yml' --include='*.yaml' \
      --include='*.js' --include='*.mjs' --include='*.cjs' --include='*.ts' --include='Makefile' \
      --include='Dockerfile*' --include='*.py' \
      --exclude-dir=node_modules --exclude-dir=.git --exclude-dir=archive --exclude-dir=.wrangler \
      --exclude-dir=.venv --exclude-dir=.svelte-kit . | grep -v -- '--remote' || true
  )"
  # A comment line cannot run a command. Comments that warn against a local run are allowed.
  hits="$(printf '%s\n' "$hits" | grep -Ev '^[^:]+:[0-9]+:[[:space:]]*(#|//|\*|--)' | grep -v '^$' || true)"
  if [[ -n "$hits" ]]; then
    echo "$hits" >&2
    fail "E-14: a file runs wrangler dev with no --remote. Use wrangler deploy or wrangler dev --remote."
  fi
  if [[ -e "$WORKER_DIR/.dev.vars" ]]; then
    fail "E-14: $WORKER_DIR/.dev.vars exists. A local run needs it. Remove the file."
  fi
  log "E-14 passed: no file runs the photo Worker with a local wrangler dev."
}

run_tests() {
  command -v node >/dev/null || fail "Node is not installed."
  log "Photo Worker tests with a mock origin (node $(node --version))"
  cd "$WORKER_DIR"
  node --test --test-reporter=dot test/*.test.js
  log "The photo Worker tests passed."
}

check_e14
run_tests
