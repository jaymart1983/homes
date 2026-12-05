"""Container health check of the worker: python -m scout.jobs.health.

The worker is healthy when it wrote a heartbeat row in the last 3 heartbeat intervals.
The check reads only the age of the alive file. It opens no network connection.
"""

from __future__ import annotations

import sys
import time

from scout.jobs.heartbeat import HEARTBEAT_INTERVAL_S, alive_file

MAX_AGE_S = 3 * HEARTBEAT_INTERVAL_S


def check(max_age_s: float = MAX_AGE_S) -> tuple[bool, str]:
    """Return (healthy, message)."""
    path = alive_file()
    try:
        age = time.time() - path.stat().st_mtime
    except FileNotFoundError:
        return False, f"The worker wrote no heartbeat yet ({path} does not exist)."
    if age > max_age_s:
        return False, f"The last heartbeat is {age:.0f} s old. The limit is {max_age_s:.0f} s."
    return True, f"The last heartbeat is {age:.0f} s old."


def main() -> int:
    healthy, message = check()
    print(message)
    return 0 if healthy else 1


if __name__ == "__main__":
    sys.exit(main())
