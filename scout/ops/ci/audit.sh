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
# CVE-2026-137940 (GHSA-rr9w-vmjp-9cg9): Pillow 13.0.0 has no upstream fix yet (2026-12-23) and only affects
# PIL.ImageMath integer div/mod on mode-I TIFFs, which this codebase never uses. Remove once a fixed Pillow ages 7 days.
uvx --from "pip-audit==$PIP_AUDIT_VERSION" pip-audit --strict --require-hashes --disable-pip \
  --ignore-vuln CVE-2026-137940 \
  -r "$work/requirements.txt"

cd "$SCOUT_DIR/web"
log "npm audit (shipped packages)"
# The site is static files. Only the "dependencies" packages reach the browser.
# Build tools (devDependencies) never ship. A build-tool advisory is a warning, not a failure (owner, 2026-11-17).
npm audit --omit=dev --audit-level=high
log "npm audit (build tools, warning only)"
npm audit --audit-level=high || log "WARNING: build-tool advisories. Update them when a fixed version is 7 days old."
log "Dependency audit passed."
