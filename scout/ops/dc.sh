#!/usr/bin/env bash
# Run docker compose for the Scout stack with the current release.
#
# Usage: dc.sh <compose arguments>
# Examples:
#   dc.sh ps
#   dc.sh logs --tail 100 app
#   dc.sh up -d db
#
# The script reads the host env file and the release file state/release.env.
# Use deploy.sh to change the app version. Use rollback.sh to go back one version.
# Do not run "dc.sh up -d app" to change the version. It starts the current release only.
set -euo pipefail
SCRIPT_NAME="dc"
# shellcheck source=lib/common.sh
source "$(dirname "$0")/lib/common.sh"
load_host_env
dc "$@"
