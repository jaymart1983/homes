"""OAuth constants and the client rules of the MCP server (PLAN.md section 7.1).

Scout is its own OAuth 2.1 authorization server. The MCP endpoint /mcp is the only protected resource
in this spike. The rules:

- Claude uses a Client ID Metadata Document (CIMD) with the token method "none".
  Scout does not fetch a CIMD document. Scout accepts only the client IDs in CIMD_ALLOWLIST and uses
  the pinned copy of each document. Thus the app sends no outbound request for OAuth.
- Gemini and other apps use a manual client with a client ID and a client secret (the admin makes it).
- /register is closed. The admin can open it for 15 minutes or less (one client). Only then
  does the metadata list a registration endpoint (MCP-01).
- A public client (no secret, for example Claude CIMD) needs an exact redirect URI match.
- A confidential client (with a secret) also accepts a Google redirect URI or a known AI app callback
  (AI_APP_REDIRECT_URIS). The secret and PKCE protect the code exchange. Thus no bind window is necessary.
  The first approval with a new URI adds the URI to the client (owner decision, 2026-11-15).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import urlsplit

# Token and code lifetimes (PLAN.md section 7.1).
ACCESS_TOKEN_LIFETIME = timedelta(hours=1)
REFRESH_TOKEN_LIFETIME = timedelta(days=90)
CODE_LIFETIME = timedelta(minutes=5)

# Scopes. The order is the display order on the consent page.
SCOPE_READ = "scout:read"
SCOPE_WRITE = "scout:write"
ALL_SCOPES = (SCOPE_READ, SCOPE_WRITE)
# Scopes that the 401 challenge names.
CHALLENGE_SCOPES = (SCOPE_READ, SCOPE_WRITE)
# Scope values that a client can send and that Scout ignores. Scout does not issue offline_access,
# but each grant gets a refresh token. The mail is gone (AIR-PLAN S1). A client that still asks for
# mail:read gets no error. Scout ignores the scope.
IGNORED_SCOPES = frozenset({"offline_access", "mail:read"})

# The MCP path of the couple endpoint. The agent endpoint /mcp/agent is not part of this spike.
MCP_PATH = "/mcp"

# Token prefixes. A secret scanner can find a leaked token by its prefix.
ACCESS_PREFIX = "sgat_"
REFRESH_PREFIX = "sgrt_"
CODE_PREFIX = "sgac_"
CLIENT_SECRET_PREFIX = "sgcs_"  # noqa: S105 (a prefix, not a secret)

# Limits for request values.
# Gemini sends a state value of more than 1,000 characters (seen 2026-11-15: 1,036).
MAX_STATE_LENGTH = 4096
MAX_REDIRECT_URI_LENGTH = 400
MAX_FORM_BYTES = 16 * 1024
MAX_CLIENT_NAME_LENGTH = 80
MAX_REDIRECT_URIS = 5

# Dynamic Client Registration window (PLAN.md section 7.1: "The admin opens it for 10 minutes only").
REGISTER_MAX_MINUTES = 15
REGISTER_DEFAULT_MINUTES = 15

# Rate limits of /token (MCP-01). Claude calls come from a few Anthropic addresses. Thus the main key is
# the pair of client ID and address. The address alone has a higher limit. Both count failures in
# 15 minutes (scout.auth.ratelimit.WINDOW).
TOKEN_MAX_FAILURES_CLIENT_IP = 20
TOKEN_MAX_FAILURES_IP = 100

# The prefix of each Google redirect URI for a Gemini custom app (research/mcp-gemini.md Verification).
# Scout permits the paths /r/ and /a/ only. The sandbox host and the test host are not permitted.
GOOGLE_REDIRECT_PREFIX = "https://oauth-redirect.googleusercontent.com/"
GOOGLE_REDIRECT_PATHS = ("/r/", "/a/")


@dataclass(frozen=True)
class CimdClient:
    """A pinned copy of one Client ID Metadata Document."""

    client_id: str
    client_name: str
    client_kind: str
    redirect_uris: tuple[str, ...]


# Pinned CIMD documents. Copied from https://claude.ai/oauth/mcp-oauth-client-metadata on 2026-11-14.
# The document lists one redirect URI and "token_endpoint_auth_method": "none".
# If Anthropic changes the document, the authorize step fails with a clear error. Then update this copy.
CLAUDE_CIMD = CimdClient(
    client_id="https://claude.ai/oauth/mcp-oauth-client-metadata",
    client_name="Claude",
    client_kind="claude",
    redirect_uris=("https://claude.ai/api/mcp/auth_callback",),
)

CIMD_ALLOWLIST: dict[str, CimdClient] = {CLAUDE_CIMD.client_id: CLAUDE_CIMD}

# Exact callback URIs of known AI apps. A confidential client accepts each of them with no registration.
# Add a URI here only for an AI app that the owner uses.
AI_APP_REDIRECT_URIS: tuple[str, ...] = (CLAUDE_CIMD.redirect_uris[0],)


def issuer(public_origin: str) -> str:
    """Return the issuer identifier. It is the app origin with no trailing slash."""
    return public_origin.rstrip("/")


def resource_url(public_origin: str) -> str:
    """Return the resource URL of the couple MCP endpoint."""
    return issuer(public_origin) + MCP_PATH


def resource_metadata_url(public_origin: str) -> str:
    """Return the URL of the protected resource metadata for /mcp (RFC 9728 path form)."""
    return issuer(public_origin) + "/.well-known/oauth-protected-resource" + MCP_PATH


def normalize_resource(value: str) -> str:
    """Remove one trailing slash. A client can send the resource URL with or without it."""
    return value[:-1] if value.endswith("/") and value.count("/") > 3 else value


def is_google_redirect(uri: str) -> bool:
    """Return True for a Google redirect URI of a Gemini custom app."""
    if not uri.startswith(GOOGLE_REDIRECT_PREFIX):
        return False
    parts = urlsplit(uri)
    return (
        parts.scheme == "https"
        and parts.netloc == "oauth-redirect.googleusercontent.com"
        and parts.path.startswith(GOOGLE_REDIRECT_PATHS)
        and len(parts.path) > 3
        and not parts.query
        and not parts.fragment
        and len(uri) <= MAX_REDIRECT_URI_LENGTH
    )


def is_known_ai_redirect(uri: str) -> bool:
    """Return True for a Google redirect URI or an exact callback URI in AI_APP_REDIRECT_URIS."""
    return is_google_redirect(uri) or uri in AI_APP_REDIRECT_URIS


def redirect_uri_problem(uri: str) -> str | None:
    """Return a problem text when a redirect URI cannot be registered. Return None when it is valid.

    Rules: https only, or http on a loopback host for a local test client. No fragment. No user info.
    """
    if len(uri) > MAX_REDIRECT_URI_LENGTH:
        return "The redirect URI is too long."
    try:
        parts = urlsplit(uri)
    except ValueError:
        return "The redirect URI is not a valid URL."
    if parts.fragment or "#" in uri:
        return "The redirect URI must not have a fragment."
    if parts.username or parts.password:
        return "The redirect URI must not have user information."
    if not parts.hostname:
        return "The redirect URI has no host."
    if parts.scheme == "https":
        return None
    if parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1", "::1"):
        return None
    return "The redirect URI must use https, or http on localhost for a local test."


def client_kind_for_redirect(uri: str) -> str:
    """Return the client kind from a redirect URI. Scout never uses client_name for this."""
    if is_google_redirect(uri):
        return "gemini"
    if uri in CLAUDE_CIMD.redirect_uris:
        return "claude"
    return "mcp_other"


def client_kind_for(client_id: str, redirect_uris: tuple[str, ...] | list[str]) -> str:
    """Return the client kind from the CIMD client ID or the redirect URIs (subsystem-shared-chat.md 5.2).

    Rules:
    - A client ID in the CIMD allowlist gives the kind of the pinned document.
    - Else each redirect URI gives a kind. One kind for all URIs gives that kind.
    - Mixed kinds or no URI give mcp_other.
    Scout never uses the self-asserted client_name for this value.
    """
    pinned = CIMD_ALLOWLIST.get(client_id)
    if pinned is not None:
        return pinned.client_kind
    kinds = {client_kind_for_redirect(uri) for uri in redirect_uris}
    return kinds.pop() if len(kinds) == 1 else "mcp_other"


def rotates_refresh(redirect_uris: tuple[str, ...] | list[str]) -> bool:
    """Return False when a redirect URI is a Google URI. Google asks for no refresh rotation."""
    return not any(is_google_redirect(uri) for uri in redirect_uris)
