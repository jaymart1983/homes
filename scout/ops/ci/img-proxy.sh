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

# e14_hits DIR prints each line under DIR that runs wrangler dev with no --remote flag.
e14_hits() {
  local dir="$1" hits pattern
  # The pattern is in two parts, so that this script does not match itself.
  # The optional "@<version>" part finds a pinned run such as "npx --yes wrangler@4.156.0 dev".
  pattern='wrangler(@[^[:space:]]+)?[[:space:]]+'"dev"'([[:space:]]|$|")'
  hits="$(
    cd "$dir" && grep -rEnI "$pattern" \
      --include='*.sh' --include='*.json' --include='*.toml' --include='*.yml' --include='*.yaml' \
      --include='*.js' --include='*.mjs' --include='*.cjs' --include='*.ts' --include='Makefile' \
      --include='Dockerfile*' --include='*.py' \
      --exclude-dir=node_modules --exclude-dir=.git --exclude-dir=archive --exclude-dir=.wrangler \
      --exclude-dir=.venv --exclude-dir=.svelte-kit . || true
  )"
  # Keep a line only when it has no full --remote flag. "--remote=false" is a local run and stays a hit.
  hits="$(printf '%s\n' "$hits" | grep -Ev -- '--remote([[:space:]]|$|"|=true)' || true)"
  # A comment line cannot run a command. Comments that warn against a local run are allowed.
  printf '%s\n' "$hits" | grep -Ev '^[^:]+:[0-9]+:[[:space:]]*(#|//|\*|--)' | grep -v '^$' || true
}

check_e14() {
  local hits
  hits="$(e14_hits "$REPO_DIR")"
  if [[ -n "$hits" ]]; then
    echo "$hits" >&2
    fail "E-14: a file starts the photo Worker in local dev mode. Use wrangler deploy or a dev run with --remote."
  fi
  if [[ -e "$WORKER_DIR/.dev.vars" ]]; then
    fail "E-14: $WORKER_DIR/.dev.vars exists. A local run needs it. Remove the file."
  fi
  log "E-14 passed: no file starts the photo Worker in local dev mode."
}

# Check the E-14 scan on fixture lines. Each "bad" line must be a hit. Each "good" line must not be a hit.
self_test_e14() {
  local tmp word bad good line
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' RETURN
  word="dev"
  bad=(
    "wrangler $word"
    "npx wrangler $word --port 8787"
    "npx --yes wrangler@4.156.0 $word"
    "npx --yes wrangler@4.156.0 $word --local"
    "wrangler $word --remote=false"
    "\"start\": \"wrangler $word\""
  )
  good=(
    "npx --yes wrangler@4.156.0 deploy"
    "npx --yes wrangler@4.156.0 $word --remote"
    "wrangler $word --remote --port 8787"
    "wrangler $word --remote=true"
    "# Do not run wrangler $word here."
    "wrangler devices"
  )
  for line in "${bad[@]}"; do
    printf '%s\n' "$line" >"$tmp/run.sh"
    [[ -n "$(e14_hits "$tmp")" ]] || fail "E-14 self-test: the scan did not find: $line"
  done
  for line in "${good[@]}"; do
    printf '%s\n' "$line" >"$tmp/run.sh"
    [[ -z "$(e14_hits "$tmp")" ]] || fail "E-14 self-test: the scan found an allowed line: $line"
  done
  log "The E-14 self-test passed."
}

run_tests() {
  command -v node >/dev/null || fail "Node is not installed."
  log "Photo Worker tests with a mock origin (node $(node --version))"
  cd "$WORKER_DIR"
  node --test --test-reporter=dot test/*.test.js
  log "The photo Worker tests passed."
}

self_test_e14
check_e14
run_tests
