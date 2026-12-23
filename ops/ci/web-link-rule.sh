#!/usr/bin/env bash
# Self-test of the portal link rule: only src/lib/listing/links.ts may build external portal links.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"
cd "$REPO_DIR/web"

LINK_MODULE="src/lib/listing/links.ts"
RULE="no-restricted-syntax"

lint_as() {
  local file="$1" name="$2"
  npx --no-install eslint --stdin --stdin-filename "$name" <"lint-fixtures/$file" 2>&1
}

must_fail() {
  local file="$1" name="$2" text="$3" count="$4" out found
  if out="$(lint_as "$file" "$name")"; then
    fail "eslint accepted lint-fixtures/$file as $name. The portal link rule is not active."
  fi
  found="$(grep "$RULE" <<<"$out" | grep -c "$text" || true)"
  [[ "$found" -eq "$count" ]] ||
    fail "lint-fixtures/$file as $name: $found findings with '$text', expected $count. Output: $out"
  log "lint-fixtures/$file fails as $name with $count findings, as expected."
}

must_pass() {
  local file="$1" name="$2" out
  out="$(lint_as "$file" "$name")" || fail "eslint refused lint-fixtures/$file as $name. Output: $out"
  log "lint-fixtures/$file passes as $name, as expected."
}

PORTAL="Do not write a portal URL"
must_fail portal-url.ts src/lib/place/fixture.ts "$PORTAL" 1
must_fail portal-url-template.ts src/lib/place/fixture.ts "$PORTAL" 1
must_fail portal-url-regex.ts src/lib/place/fixture.ts "$PORTAL" 1
must_fail portal-image-host.ts src/lib/place/fixture.ts "$PORTAL" 2
must_fail portal-href.svelte src/lib/place/Fixture.svelte "$PORTAL" 2
must_fail blank-link-no-rel.svelte src/lib/place/Fixture.svelte "must have rel=" 4
must_fail link-prefetch.svelte src/lib/place/Fixture.svelte "Do not use a prefetch" 1

must_pass portal-link-forms-ok.ts "$LINK_MODULE"
must_fail portal-link-forms-ok.ts src/lib/listing/other.ts "$PORTAL" 3
must_fail portal-link-forms-ok.ts src/routes/+page.ts "$PORTAL" 3
must_fail portal-link-forms-bad.ts "$LINK_MODULE" "$PORTAL" 7
must_fail portal-image-host.ts "$LINK_MODULE" "$PORTAL" 2
npx --no-install eslint "$LINK_MODULE" || fail "eslint refused $LINK_MODULE."
log "The portal link rule self-test passed."
