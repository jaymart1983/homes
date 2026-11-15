#!/usr/bin/env bash
# Self-test of the web HTML rule (PLAN.md section 9.1).
# Each file in scout/web/lint-fixtures/ must fail eslint with the expected rule.
# Run after "npm ci" in scout/web.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"
cd "$SCOUT_DIR/web"

check_fixture() {
  local file="$1" rule="$2" out
  if out="$(npx --no-install eslint --no-ignore "lint-fixtures/$file" 2>&1)"; then
    fail "eslint accepted lint-fixtures/$file. The rule $rule is not active."
  fi
  grep -q "$rule" <<<"$out" || fail "eslint rejected lint-fixtures/$file, but not with the rule $rule. Output: $out"
  log "lint-fixtures/$file fails with $rule, as expected."
}

check_fixture at-html.svelte svelte/no-at-html-tags
check_fixture at-html-db-value.svelte svelte/no-at-html-tags
check_fixture inner-html.ts no-restricted-properties
check_fixture inner-html-computed.ts no-restricted-syntax
check_fixture insert-adjacent.ts no-restricted-properties
check_fixture bind-inner-html.svelte no-restricted-syntax
check_fixture reflect-set.ts no-restricted-syntax
check_fixture object-assign.ts no-restricted-syntax
check_fixture set-html-unsafe.ts no-restricted-properties
check_fixture parse-from-string.ts no-restricted-properties
log "The HTML rule self-test passed."
