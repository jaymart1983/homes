#!/usr/bin/env bash
# Self-test of the portal link rule (work package Z-02, CLAUDE.md section 8, scout/web/eslint.config.js).
# The rule permits a portal URL only in src/lib/listing/links.ts, and only in three forms:
# the Redfin origin, the Zillow homedetails prefix and the Zillow address prefix (/homes/, 2026-11-20).
# Run after "npm ci" in scout/web.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"
cd "$SCOUT_DIR/web"

LINK_MODULE="src/lib/listing/links.ts"
RULE="no-restricted-syntax"

# Lint the text of a fixture with a given file name. Print the eslint output. Return the eslint status.
lint_as() {
  local file="$1" name="$2"
  npx --no-install eslint --stdin --stdin-filename "$name" <"lint-fixtures/$file" 2>&1
}

# The fixture must fail with the given message text, the given number of times.
must_fail() {
  local file="$1" name="$2" text="$3" count="$4" out found
  if out="$(lint_as "$file" "$name")"; then
    fail "eslint accepted lint-fixtures/$file as $name. The portal link rule is not active."
  fi
  found="$(grep "$RULE" <<<"$out" | grep -c "$text" || true)"
  [[ "$found" -eq "$count" ]] ||
    fail "lint-fixtures/$file as $name: $found findings with the text '$text', but $count are necessary. Output: $out"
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

# The three link forms pass only in the link module.
must_pass portal-link-forms-ok.ts "$LINK_MODULE"
must_fail portal-link-forms-ok.ts src/lib/listing/other.ts "$PORTAL" 3
must_fail portal-link-forms-ok.ts src/routes/+page.ts "$PORTAL" 3
# Each other form fails in the link module too. The image host rule applies there too.
must_fail portal-link-forms-bad.ts "$LINK_MODULE" "$PORTAL" 7
must_fail portal-image-host.ts "$LINK_MODULE" "$PORTAL" 2
# The real link module passes.
npx --no-install eslint "$LINK_MODULE" || fail "eslint refused $LINK_MODULE."
log "The portal link rule self-test passed."
