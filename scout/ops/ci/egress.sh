#!/usr/bin/env bash
# Egress job (work packages L2 and L3). Database tests of scout/tests/egress on an empty postgis:16-3.6 server:
# provider budget and counter, parallel reservations, credit correction, check E-11 (L2).
# Deny list before DNS (E-1), allowlist, path prefixes, per-host gap and advisory lock,
# ledger rows, no key in a log line, SDK transports (L3). No test sends a request to the network.
#
# Environment:
#   CI_TAG          Unique suffix for names. Default: l2-<process id>.
#   EGRESS_SHARDS   Number of test processes, each with its own server (pytest-shards.sh). Default: 3.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

CI_TAG="$(tr 'A-Z_' 'a-z-' <<<"${CI_TAG:-l2-$$}")"
"$(dirname "$0")/pytest-shards.sh" --db "$CI_TAG" "${EGRESS_SHARDS:-3}" tests/egress ||
  fail "The egress database tests failed."
log "PASS: the egress database tests (budget, counter, E-11, E-1, allowlist, gap, SDK transports)."
