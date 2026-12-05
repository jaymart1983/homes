#!/usr/bin/env bash
# Checks of the agent repository: hashed install, ruff lint, ruff format check, tests.
# Needs uv. Run it from any folder. The Scout CI job calls it through scout/ops/ci/agents-repo.sh.
# Set SCOUT_CONTRACT_DIR to compare contracts/ with the Scout copy.
set -euo pipefail
cd "$(dirname "$0")"
venv="${AGENTS_VENV:-.venv}"
command -v uv >/dev/null || { echo "[agents] FAILED: uv is not installed." >&2; exit 1; }
echo "[agents] install the hashed test requirements"
uv venv --quiet --allow-existing --python 3.12 "$venv"
uv pip install --quiet --python "$venv/bin/python" --require-hashes -r tests/requirements.txt
echo "[agents] ruff lint"
"$venv/bin/ruff" check .
echo "[agents] ruff format check"
"$venv/bin/ruff" format --check .
echo "[agents] tests"
"$venv/bin/python" -m pytest -p no:cacheprovider
echo "[agents] Agent repository checks passed."
