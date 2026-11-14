"""Egress package. Only this package can open an outbound connection (PLAN.md section 6.2, CI check E-2).

Phase 0 has no outbound data request. The app container has an empty allowlist.
Work package L3 adds the HTTP client, the budget and the request ledger.
"""

from scout.egress.allowlist import APP_ALLOWLIST, EgressDenied, check_app_host
from scout.egress.deny import DENIED_DOMAINS, PORTAL_IMAGE_DOMAINS, is_denied_host

__all__ = [
    "APP_ALLOWLIST",
    "DENIED_DOMAINS",
    "PORTAL_IMAGE_DOMAINS",
    "EgressDenied",
    "check_app_host",
    "is_denied_host",
]
