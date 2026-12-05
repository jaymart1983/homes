#!/usr/bin/env bash
# Lint each shell script under scout/ with shellcheck. Style notes do not fail the job.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"
cd "$SCOUT_DIR"
scripts=()
while IFS= read -r f; do scripts+=("$f"); done < <(
  find . \( -name node_modules -o -name .venv \) -prune -o -type f -name '*.sh' -print | sort
)
[[ ${#scripts[@]} -gt 0 ]] || fail "No shell script found."
docker run --rm -v "$SCOUT_DIR:/mnt:ro" -w /mnt "$SHELLCHECK_IMAGE" -x -P SCRIPTDIR -S warning "${scripts[@]}"
log "shellcheck passed on ${#scripts[@]} script(s)."
