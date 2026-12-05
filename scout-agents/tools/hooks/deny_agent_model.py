#!/usr/bin/env python3
"""PreToolUse hook on the Agent tool (design section 6.3, model control).

The hook reads the hook input JSON on stdin. It refuses these Agent calls:
- a call with a model parameter (any value, also null or an empty text),
- a call with a subagent_type other than photo-screener, photo-verifier, web-researcher and area-researcher,
- a call that the hook cannot read.
The file model field of each subagent then sets the model. Exit code 2 refuses the call.
The agent runtime shows the stderr text to the model. Exit code 0 lets the call continue.
The hook uses only the standard library.
"""

from __future__ import annotations

import json
import sys

AGENT_TOOLS = frozenset({"Agent", "Task"})
ALLOWED_SUBAGENTS = frozenset({"photo-screener", "photo-verifier", "web-researcher", "area-researcher"})


def decide(event: object) -> tuple[bool, str]:
    """Give (allowed, reason) for one hook input."""
    if not isinstance(event, dict):
        return False, "The hook input is not a JSON object. The hook refuses the call."
    tool = event.get("tool_name")
    if tool not in AGENT_TOOLS:
        return True, ""
    tool_input = event.get("tool_input")
    if not isinstance(tool_input, dict):
        return False, "The Agent call has no input object. The hook refuses the call."
    if "model" in tool_input:
        return False, (
            "The Agent call has a model parameter. Never pass a model parameter to the Agent tool. "
            "Call the Agent tool again without the model parameter."
        )
    subagent = tool_input.get("subagent_type")
    if subagent not in ALLOWED_SUBAGENTS:
        return False, (
            "The subagent type is not permitted. "
            "Use only photo-screener, photo-verifier, web-researcher or area-researcher."
        )
    return True, ""


def main(stdin=None, stderr=None) -> int:
    stdin = stdin or sys.stdin
    stderr = stderr or sys.stderr
    try:
        event = json.loads(stdin.read())
    except (ValueError, OSError):
        event = None
    allowed, reason = decide(event)
    if allowed:
        return 0
    print(reason, file=stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
