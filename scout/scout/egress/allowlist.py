"""Egress allowlist of the app container (PLAN.md section 6.1).

The app container sends no data request. Its allowlist is empty. The Cloudflare Tunnel runs in a
separate process (cloudflared) and does not use this module.
"""

from __future__ import annotations

from scout.egress.deny import is_denied_host

# The app allowlist is empty in each phase. Only the worker container calls a data source.
APP_ALLOWLIST: frozenset[str] = frozenset()


class EgressDenied(RuntimeError):
    """The egress rules refuse the request. The request did not leave the process."""


def check_app_host(host: str) -> None:
    """Refuse each outbound host for the app container.

    The function raises EgressDenied before any DNS query. The deny list wins over each allowlist.
    """
    if is_denied_host(host):
        raise EgressDenied(f"The host {host!r} is on the portal deny list. The request did not leave.")
    if host.strip().lower().rstrip(".") not in APP_ALLOWLIST:
        raise EgressDenied(f"The host {host!r} is not on the app allowlist. The app allowlist is empty.")
