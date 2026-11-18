#!/usr/bin/env bash
# Python checks: lock check, ruff lint, ruff format, unit tests, E-2 egress import check.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"
cd "$SCOUT_DIR"
log "uv lock check"
uv lock --check
uv sync --locked
log "ruff lint"
uv run --locked ruff check .
log "ruff format check"
uv run --locked ruff format --check .
log "unit tests (PY_SHARDS processes, default 3)"
"$SCOUT_DIR/ops/ci/pytest-shards.sh" "py-$$" "${PY_SHARDS:-3}" tests
log "E-2 egress import check"
uv run --locked python ops/ci/check_egress_imports.py "$SCOUT_DIR"
log "Python checks passed."
