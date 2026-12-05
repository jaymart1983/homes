#!/usr/bin/env bash
# Phone shell checks (PLAN.md rows MOB-02 and MOB-03). No phone, no signing and no network request to the app.
#   1. Install from the lock file. Fail on high and critical npm audit findings.
#   2. TypeScript check of the shell code, the tests and capacitor.config.ts.
#   3. Shell tests with node --test: link rules, push registration, resume, offline page, reminder, project files.
#   4. Swift link policy tests with swiftc. Xcode is not necessary. In CI (CI=true) the tests run in the
#      pinned image SWIFT_IMAGE, and a run without swiftc and without Docker fails. Set SCOUT_SWIFT_IMAGE
#      to use the image on your computer too.
#   5. On a Mac only: the navigation proxy with a real WKWebView and a local test server on 127.0.0.1
#      (MOBILE_TEST_PORT, default 56101). The Linux CI runner has no WebKit, so this step does not run there.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

MOBILE_DIR="$SCOUT_DIR/mobile"
# Pinned Swift image for the link policy tests. Tag 6.4.1-noble, pushed 2026-10-27: 18 days old on 2026-11-14.
# Change the pin only with a new date check.
SWIFT_IMAGE="swift:6.4.1-noble@sha256:6304481cf2717966b7ba175162e397ea2f2cc3161909f2b2a5cf40036079a0f7"
if [[ "${CI:-}" == "true" ]]; then
  export SCOUT_SWIFT_IMAGE="${SCOUT_SWIFT_IMAGE:-$SWIFT_IMAGE}"
fi
command -v node >/dev/null || fail "Node is not installed."
cd "$MOBILE_DIR"
log "npm ci (node $(node --version))"
npm ci --no-audit --no-fund
log "npm audit (shipped packages)"
# Only the "dependencies" packages ship in the phone shell. Build tools (devDependencies) never ship (owner, 2026-11-17).
npm audit --omit=dev --audit-level=high
log "npm audit (build tools, warning only)"
npm audit --audit-level=high || log "WARNING: build-tool advisories. Update them when a fixed version is 7 days old."
log "TypeScript check"
npm run typecheck
log "Shell tests"
node --test --test-reporter=dot tests/*.test.ts
log "Swift link policy tests"
"$MOBILE_DIR/tests/swift/run.sh"
log "Navigation proxy test with WKWebView (Mac only)"
"$MOBILE_DIR/tests/swift/run-webkit.sh"
log "Phone shell checks passed."
