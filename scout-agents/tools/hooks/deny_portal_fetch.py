#!/usr/bin/env python3
"""PreToolUse hook on the WebFetch tool (design sections 7.3 and 10.1).

The hook refuses a WebFetch call to a listing portal, a portal image host or a subdomain of one.
It also refuses a URL that it cannot read. The WebFetch deny rules in .claude/settings.json do the
same for the exact host names. This hook also covers each subdomain.
Exit code 2 refuses the call. Exit code 0 lets the call continue. Standard library only.
"""

from __future__ import annotations

import json
import sys
import urllib.parse

PORTAL_DOMAINS = (
    "redfin.com",
    "cdn-redfin.com",
    "zillow.com",
    "zillowstatic.com",
    "realtor.com",
    "rdcpix.com",
    "homes.com",
    "trulia.com",
)


def is_portal_host(host: str) -> bool:
    host = host.lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in PORTAL_DOMAINS)


def decide(event: object) -> tuple[bool, str]:
    if not isinstance(event, dict):
        return False, "The hook input is not a JSON object. The hook refuses the call."
    if event.get("tool_name") != "WebFetch":
        return True, ""
    tool_input = event.get("tool_input")
    url = tool_input.get("url") if isinstance(tool_input, dict) else None
    if not isinstance(url, str) or not url:
        return False, "The WebFetch call has no URL. The hook refuses the call."
    try:
        host = urllib.parse.urlsplit(url.strip()).hostname or ""
    except ValueError:
        host = ""
    if not host:
        return False, "The hook cannot read the host of the URL. The hook refuses the call."
    if is_portal_host(host):
        return False, "Scout agents never fetch a listing portal page or a portal image. Use other sources."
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
