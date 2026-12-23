#!/usr/bin/env bash
# AG-7: checks of the agent repository copy in scout-agents/.
# 1. The contract copy in scout-agents/contracts/ is an exact copy of scout/contracts/agent/.
# 2. scout-agents/ci.sh: hashed install, ruff, tests (hooks, tools, prompts, secret and listing-data scan).
# 3. pip-audit on the hashed requirement files of the agent repository.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"
agents="$REPO_DIR/scout-agents"
[[ -d "$agents" ]] || fail "The folder scout-agents/ does not exist."

log "agent contract copy check"
python3 "$SCOUT_DIR/ops/ci/check_agent_contract.py" compare "$SCOUT_DIR/contracts/agent" "$agents/contracts"

log "agent repository checks"
SCOUT_CONTRACT_DIR="$SCOUT_DIR/contracts/agent" "$agents/ci.sh"

log "pip-audit $PIP_AUDIT_VERSION on the agent requirements"
# CVE-2026-137940 (GHSA-rr9w-vmjp-9cg9): Pillow 13.0.0 has no upstream fix yet (2026-12-23) and only affects
# PIL.ImageMath integer div/mod on mode-I TIFFs, which this codebase never uses. Remove once a fixed Pillow ages 7 days.
for req in "$agents/tools/requirements.txt" "$agents/tests/requirements.txt"; do
  uvx --from "pip-audit==$PIP_AUDIT_VERSION" pip-audit --strict --require-hashes --disable-pip \
    --ignore-vuln CVE-2026-137940 -r "$req"
done
log "Agent repository checks passed."
