#!/usr/bin/env bash
# Email Worker checks (PLAN.md row M2, subsystem-mail.md section 5.1).
#   W-1. wrangler.toml: no HTTP route, no workers.dev URL, no preview URL, the R2 binding INBOUND on the
#        bucket scout-mail-inbound, and no address in the file. No .dev.vars file.
#   W-2. The Worker source and the T3 test Workers have no fetch(), no text decode, no MIME parse and
#        no package import.
#   W-3. The Worker tests with mock bindings (node --test). The tests send no request.
#   W-4. The address check (check-mail-addresses.sh).
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

EDGE="$SCOUT_DIR/ops/cloudflare/mail-edge"
TOML="$EDGE/wrangler.toml"

# Print the lines of file $1 with no comment lines.
code_lines() { grep -Ev '^[[:space:]]*(#|//|\*|/\*)' "$1" || true; }

w1() {
  local body
  body="$(code_lines "$TOML")"
  grep -Eq '^main = "src/index.ts"$' <<<"$body" || fail "W-1: main is not src/index.ts."
  grep -Eq '^workers_dev = false$' <<<"$body" || fail "W-1: workers_dev must be false."
  grep -Eq '^preview_urls = false$' <<<"$body" || fail "W-1: preview_urls must be false."
  ! grep -Eq '^[[:space:]]*(route|routes)[[:space:]]*=' <<<"$body" || fail "W-1: the Worker must have no HTTP route."
  grep -Eq '^binding = "INBOUND"$' <<<"$body" || fail "W-1: the R2 binding INBOUND is missing."
  grep -Eq '^bucket_name = "scout-mail-inbound"$' <<<"$body" || fail "W-1: the bucket is not scout-mail-inbound."
  ! grep -q '@' <<<"$body" || fail "W-1: wrangler.toml has an address. Put addresses in the Worker secrets."
  [[ ! -e "$EDGE/.dev.vars" ]] || fail "W-1: $EDGE/.dev.vars exists. Remove it. Secrets go to wrangler secret put."
  log "W-1 passed: no route, no workers.dev URL, no preview URL, the INBOUND binding, no address."
}

w2() {
  local f body
  for f in "$EDGE"/src/*.ts "$EDGE"/t3/*.ts; do
    body="$(code_lines "$f")"
    ! grep -Eq '\bfetch\b' <<<"$body" || fail "W-2: $(basename "$f") uses fetch. The Worker must not call a host."
    ! grep -Eq 'TextDecoder|\.text\(\)|\.json\(\)' <<<"$body" || fail "W-2: $(basename "$f") decodes bytes as text."
    ! grep -Eiq 'mime' <<<"$body" || fail "W-2: $(basename "$f") names MIME. The Worker must not parse MIME."
    ! grep -Eq "from \"[^.]|from '[^.]|import\(" <<<"$body" || fail "W-2: $(basename "$f") imports a package."
  done
  log "W-2 passed: no fetch, no text decode, no MIME parse, no package import."
}

w3() {
  command -v node >/dev/null || fail "Node is not installed."
  log "W-3: Email Worker tests with mock bindings (node $(node --version))"
  (cd "$EDGE" && node --test --test-timeout=60000 --test-reporter=dot test/*.test.ts)
  log "W-3 passed: the Email Worker tests passed."
}

w1
w2
w3
"$(dirname "$0")/check-mail-addresses.sh"
log "Email Worker checks passed."
