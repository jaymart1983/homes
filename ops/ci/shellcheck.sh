#!/usr/bin/env bash
# Lint all shell scripts across the repository with shellcheck.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"
cd "$REPO_DIR"
scripts=()
while IFS= read -r f; do scripts+=("$f"); done < <(
  find . \( -name .git -o -name node_modules -o -name vendor \) -prune -o -type f -name '*.sh' -print | sort
)
[[ ${#scripts[@]} -gt 0 ]] || fail "No shell script found."
docker run --rm -v "$REPO_DIR:/mnt:ro" -w /mnt "$SHELLCHECK_IMAGE" -x -P SCRIPTDIR -S warning "${scripts[@]}"
log "shellcheck passed on ${#scripts[@]} script(s)."
