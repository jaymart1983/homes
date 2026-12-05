#!/usr/bin/env bash
# App database tests of work package P0-06 (auth, CSRF, rate limit, explorer, read API, E-8).
# The script runs the tests in scout/tests/app in APP_DB_SHARDS processes (pytest-shards.sh).
# Each process gets its own empty postgis:16-3.6 server on a free local port and SCOUT_TEST_PG_URL.
# The script removes the containers at the end.
#
# Environment:
#   CI_TAG         Unique suffix for the container names. Default: "ci-<process id>".
#   APP_DB_SHARDS  Number of test processes. Default: 4.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

CI_TAG="${CI_TAG:-ci-$$}"
"$(dirname "$0")/pytest-shards.sh" --db "app-$CI_TAG" "${APP_DB_SHARDS:-4}" tests/app
log "The app database tests passed."
