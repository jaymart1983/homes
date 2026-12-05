"""Egress package. Only this package can open an outbound connection (PLAN.md section 6.2, CI check E-2).

Parts:
- deny.py: the deny list in code (portals, portal image hosts, permit portals).
- allowlist.py: the empty allowlist of the app container.
- http.py: EgressHttpClient, the only HTTP client (work package L3). Deny list, provider allowlist,
  path prefixes, per-host gap and the request ledger.
- budget.py: the provider budget and the request counter (work package L2).
- sdk.py: adapters that give an SDK its transport from EgressHttpClient.

Import http.py, budget.py and sdk.py from their modules. This file imports only the light parts,
because the app imports it for the output filter.
"""

from scout.egress.allowlist import APP_ALLOWLIST, EgressDenied, check_app_host
from scout.egress.deny import (
    DENIED_DOMAINS,
    EGRESS_DENIED_DOMAINS,
    PORTAL_IMAGE_DOMAINS,
    is_denied_host,
    is_egress_denied_host,
)

__all__ = [
    "APP_ALLOWLIST",
    "DENIED_DOMAINS",
    "EGRESS_DENIED_DOMAINS",
    "PORTAL_IMAGE_DOMAINS",
    "EgressDenied",
    "check_app_host",
    "is_denied_host",
    "is_egress_denied_host",
]
