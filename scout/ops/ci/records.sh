#!/usr/bin/env bash
# Records job (phase 3 track B, first package PC-2). Database tests of scout/tests/records on an empty
# postgis:16-3.6 server: the parcel match storage (core.parcel and core.listing_context).
#
# Environment:
#   CI_TAG           Unique suffix for names. Default: records-<process id>.
#   RECORDS_SHARDS   Number of test processes, each with its own server (pytest-shards.sh). Default: 3.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

CI_TAG="$(tr 'A-Z_' 'a-z-' <<<"${CI_TAG:-records-$$}")"
"$(dirname "$0")/pytest-shards.sh" --db "$CI_TAG" "${RECORDS_SHARDS:-3}" tests/records ||
  fail "The records database tests failed."
log "PASS: the records database tests (parcel match storage)."
