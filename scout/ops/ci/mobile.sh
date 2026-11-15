#!/usr/bin/env bash
# Phone shell checks (PLAN.md rows MOB-02 and MOB-03). No phone, no signing and no network request to the app.
#   1. Install from the lock file. Fail on high and critical npm audit findings.
#   2. TypeScript check of the shell code, the tests and capacitor.config.ts.
#   3. Shell tests with node --test: link rules, push registration, resume, offline page, reminder, project files.
#   4. Swift link policy tests with swiftc, if swiftc exists. Xcode is not necessary.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

MOBILE_DIR="$SCOUT_DIR/mobile"
command -v node >/dev/null || fail "Node is not installed."
cd "$MOBILE_DIR"
log "npm ci (node $(node --version))"
npm ci --no-audit --no-fund
log "npm audit"
npm audit --audit-level=high
log "TypeScript check"
npm run typecheck
log "Shell tests"
node --test --test-reporter=dot tests/*.test.ts
log "Swift link policy tests"
"$MOBILE_DIR/tests/swift/run.sh"
log "Phone shell checks passed."
