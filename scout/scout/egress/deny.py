"""Deny list in code (PLAN.md section 6.2). No setting can change this list.

The list holds each listing portal and each portal image host. Each subdomain is denied too.
The egress client (scout/scout/egress/http.py) also refuses the city permit portal hosts
(EGRESS_DENIED_DOMAINS). The output filter uses only DENIED_DOMAINS, because the area report
can show a permit portal link as text.
"""

from __future__ import annotations

import re
from urllib.parse import unquote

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

# City permit portal hosts (PLAN.md section 6.2). Scout never opens a permit portal. It shows a link only.
# Work package PC-6a records the portal of each city in scout/data/permit_portals.csv.
# Add each portal host of that file here. accela.com hosts the Accela Citizen Access portals.
PERMIT_PORTAL_DOMAINS: frozenset[str] = frozenset({"accela.com"})

# The egress client refuses each of these domains and each subdomain before the DNS query.
EGRESS_DENIED_DOMAINS: frozenset[str] = DENIED_DOMAINS | PERMIT_PORTAL_DOMAINS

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


def is_egress_denied_host(host: str) -> bool:
    """Return True when the egress client must refuse the host.

    The list holds the portals, the portal image hosts and the permit portals.
    """
    return matches_domain(host, EGRESS_DENIED_DOMAINS)


# A host name in free text: labels of letters, digits and hyphens, joined by dots.
_HOST_IN_TEXT_RE = re.compile(
    r"(?<![a-z0-9-])((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63})(?![a-z0-9-])"
)


def portal_hosts_in_text(text: str) -> set[str]:
    """Return each denied host name in the text. The function decodes percent escapes two times first.

    The egress client uses it on the query string. A portal URL in a query string can make a provider
    open the portal for Scout. Only an unblocker_api provider can get a portal URL, and only in the body.
    """
    plain = unquote(unquote(text)).lower()
    return {name for name in _HOST_IN_TEXT_RE.findall(plain) if matches_domain(name, EGRESS_DENIED_DOMAINS)}
