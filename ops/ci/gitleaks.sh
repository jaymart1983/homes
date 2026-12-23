#!/usr/bin/env bash
# Secret scan of the full git history with gitleaks. The report hides each secret value.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"
cd "$REPO_DIR"
config_args=()
[[ -f "$REPO_DIR/.gitleaks.toml" ]] && config_args=(--config /repo/.gitleaks.toml)
docker run --rm -v "$REPO_DIR:/repo:ro" -w /repo "$GITLEAKS_IMAGE" \
  git /repo --redact --no-banner --verbose=false "${config_args[@]}"
log "gitleaks passed."
