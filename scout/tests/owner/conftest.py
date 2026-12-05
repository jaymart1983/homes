"""Fixtures for the tests of the owner test kits (work package OWNER-TESTS).

The kit scripts live in scout/ops/tests/owner/. They are scripts, not a package, so the tests add the
folder to sys.path. No test sends a network request.
"""

from __future__ import annotations

import sys
from pathlib import Path

KIT_DIR = Path(__file__).resolve().parents[2] / "ops" / "tests" / "owner"
if str(KIT_DIR) not in sys.path:
    sys.path.insert(0, str(KIT_DIR))
