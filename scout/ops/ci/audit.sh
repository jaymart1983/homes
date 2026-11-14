#!/usr/bin/env bash
# Dependency audit: pip-audit on the locked Python packages, npm audit on the web lock file.
# npm audit fails on high and critical findings. Low and moderate findings in build tools are reported only.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

cd "$SCOUT_DIR"
uv export --locked --all-groups --format requirements-txt --no-emit-project -o "$work/requirements.txt" >/dev/null
log "pip-audit $PIP_AUDIT_VERSION"
uvx --from "pip-audit==$PIP_AUDIT_VERSION" pip-audit --strict --require-hashes --disable-pip \
  -r "$work/requirements.txt"

cd "$SCOUT_DIR/web"
log "npm audit"
npm audit --audit-level=high
log "Dependency audit passed."
