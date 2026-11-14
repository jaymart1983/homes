"""Deny list in code (PLAN.md section 6.2). No setting can change this list.

The list holds each listing portal and each portal image host. Each subdomain is denied too.
"""

from __future__ import annotations

DENIED_DOMAINS: frozenset[str] = frozenset(
    {
        "redfin.com",
        "zillow.com",
        "realtor.com",
        "homes.com",
        "trulia.com",
        "cdn-redfin.com",
        "rdcpix.com",
        "zillowstatic.com",
        "truliacdn.com",
        "move.com",
    }
)

# Hosts that serve only portal images. The output filter (E-8) removes each URL on these hosts.
PORTAL_IMAGE_DOMAINS: frozenset[str] = frozenset(
    {
        "cdn-redfin.com",
        "rdcpix.com",
        "zillowstatic.com",
        "truliacdn.com",
    }
)


def _normalize(host: str) -> str:
    """Return the host in lower case with no trailing dot and no port."""
    host = host.strip().lower().rstrip(".")
    if host.startswith("[") and "]" in host:
        return host[1 : host.index("]")]
    if host.count(":") == 1:
        host = host.split(":", 1)[0]
    return host


def matches_domain(host: str, domains: frozenset[str]) -> bool:
    """Return True when the host is one of the domains or a subdomain of one."""
    name = _normalize(host)
    if not name:
        return False
    parts = name.split(".")
    return any(".".join(parts[i:]) in domains for i in range(len(parts)))


def is_denied_host(host: str) -> bool:
    """Return True when the host is a listing portal, a portal image host or a subdomain of one."""
    return matches_domain(host, DENIED_DOMAINS)
