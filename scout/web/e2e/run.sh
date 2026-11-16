#!/usr/bin/env bash
# Browser tests of the web shell and the map (P0-07).
#
# Playwright goes into scout/web/e2e/node_modules only, with no package.json entry.
# Reason: the E-3 source check (scout/ops/ci/no-browser.sh) refuses a browser package in a
# package.json or a lock file, and no image may contain a browser. The test browser stays on the
# test computer or the CI runner.
#
# Usage (from any folder): scout/web/e2e/run.sh [playwright test arguments]
#   SKIP_BUILD=1  use the current build in scout/web/build.
set -euo pipefail

PW_VERSION="1.61.0" # Chromium revision 1228. Released more than 14 days before 2026-11-14.
WEB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$WEB_DIR"

have="$(e2e/node_modules/.bin/playwright --version 2>/dev/null || true)"
if [[ "$have" != "Version $PW_VERSION" ]]; then
  echo "[e2e] Install @playwright/test $PW_VERSION into e2e/node_modules."
  npm install --prefix e2e --no-save --no-package-lock --no-audit --no-fund "@playwright/test@$PW_VERSION"
fi

if [[ -n "${CI:-}" ]]; then
  # The local CI computer has the system packages already (scout/ops/local/ci-setup.sh runs as root).
  # Without root, "--with-deps" would stop at a sudo password prompt.
  if [[ -n "${SCOUT_LOCAL_CI:-}" ]]; then
    e2e/node_modules/.bin/playwright install --only-shell chromium
  else
    e2e/node_modules/.bin/playwright install --with-deps --only-shell chromium
  fi
fi

if [[ -z "${SKIP_BUILD:-}" ]]; then
  echo "[e2e] Build the web app."
  npm run build
fi

echo "[e2e] Run the browser tests."
exec e2e/node_modules/.bin/playwright test -c e2e/playwright.config.ts "$@"
