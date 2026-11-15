"""Protected resources of the Scout OAuth server and the role rule of each (work package AG-4a).

Scout has two MCP endpoints. Each endpoint is one OAuth protected resource (RFC 9728):

- /mcp: the couple endpoint. Only the roles admin and member can hold a token for it.
- /mcp/agent: the agent endpoint (subsystem-ai-agents.md section 4.1). Only the role agent can hold
  a token for it. The scope mail:read is not available on it.

The rules:
1. /authorize accepts only the resource URL of one of these endpoints.
2. A user can approve a grant only for a resource of his or her role.
3. The token endpoint issues a token only to a user whose role can hold a token for its resource.
4. Each endpoint accepts only a token for its own resource URL and of a role of the endpoint.
   A valid token of a wrong role gets 403. A token of a correct role for the other resource gets 401.

This module holds no state and reads no database. The token store and the MCP endpoints use it.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

from scout.auth import oauth_config as cfg


@dataclass(frozen=True)
class ProtectedResource:
    """One MCP endpoint as an OAuth protected resource."""

    path: str
    name: str
    roles: frozenset[str]
    # Scopes that a token for this resource can hold. Scout drops each other scope.
    scopes: tuple[str, ...]
    # Scopes that the 401 challenge names. A client asks for these scopes.
    challenge_scopes: tuple[str, ...]
    # Scope that each request to the endpoint needs.
    required_scope: str
    # Value of ops.mcp_call.endpoint for a call to this endpoint.
    audit_endpoint: str

    def url(self, public_origin: str) -> str:
        """Return the resource URL. It is the exact endpoint URL with its path."""
        return cfg.issuer(public_origin) + self.path

    def metadata_url(self, public_origin: str) -> str:
        """Return the URL of the protected resource metadata (RFC 9728 path form)."""
        return cfg.issuer(public_origin) + "/.well-known/oauth-protected-resource" + self.path

    def metadata(self, public_origin: str) -> dict:
        """Return the RFC 9728 document of this resource."""
        return {
            "resource": self.url(public_origin),
            "authorization_servers": [cfg.issuer(public_origin)],
            "scopes_supported": list(self.scopes),
            "bearer_methods_supported": ["header"],
            "resource_name": self.name,
        }


COUPLE_MCP = ProtectedResource(
    path=cfg.MCP_PATH,
    name="Scout Guide",
    roles=frozenset({"admin", "member"}),
    scopes=cfg.ALL_SCOPES,
    challenge_scopes=cfg.CHALLENGE_SCOPES,
    required_scope=cfg.SCOPE_READ,
    audit_endpoint="mcp",
)

AGENT_MCP = ProtectedResource(
    path=cfg.MCP_PATH + "/agent",
    name="Scout Agent",
    roles=frozenset({"agent"}),
    scopes=(cfg.SCOPE_READ, cfg.SCOPE_WRITE),
    challenge_scopes=(cfg.SCOPE_READ, cfg.SCOPE_WRITE),
    required_scope=cfg.SCOPE_READ,
    audit_endpoint="mcp_agent",
)

RESOURCES: tuple[ProtectedResource, ...] = (COUPLE_MCP, AGENT_MCP)

# The role sets must not overlap. Then one user can use only one endpoint (test_ag_4a_unit.py checks it).


def for_url(public_origin: str, url: str) -> ProtectedResource | None:
    """Return the resource with this exact URL (one trailing slash is permitted). Return None if none."""
    wanted = cfg.normalize_resource(url)
    for resource in RESOURCES:
        if resource.url(public_origin) == wanted:
            return resource
    return None


def for_stored_url(url: str) -> ProtectedResource | None:
    """Return the resource of a resource URL from a code row or a token row. Match the path only.

    /authorize checked the full URL against the public origin before Scout stored it.
    """
    try:
        path = urlsplit(url).path
    except ValueError:
        return None
    for resource in RESOURCES:
        if resource.path == path:
            return resource
    return None


def role_can_hold(role: str | None, resource_url: str) -> bool:
    """Return True when a user of this role can hold a token for this stored resource URL."""
    resource = for_stored_url(resource_url)
    return resource is not None and role is not None and role in resource.roles


def granted_scopes(resource: ProtectedResource, wanted: tuple[str, ...]) -> tuple[str, ...]:
    """Return the scopes of wanted that a token for this resource can hold, in the order of wanted."""
    return tuple(scope for scope in wanted if scope in resource.scopes)


@dataclass(frozen=True)
class BearerDecision:
    """The result of the token check of one MCP request."""

    status: int  # 200 (allow), 401 or 403
    error: str | None = None
    description: str | None = None

    @property
    def allowed(self) -> bool:
        return self.status == 200


def bearer_decision(
    resource: ProtectedResource,
    *,
    has_token: bool,
    role: str | None,
    resource_match: bool,
    scopes: tuple[str, ...],
) -> BearerDecision:
    """Decide the result of the token check for one request to an MCP endpoint.

    - has_token: the request has a Bearer token.
    - role: the role of the token user when the token is valid for any Scout resource, else None.
    - resource_match: the token is valid for the resource of this endpoint.
    - scopes: the scopes of the token when resource_match is True.
    """
    if not has_token:
        return BearerDecision(401, None, "Sign in to Scout first.")
    if role is None:
        return BearerDecision(401, "invalid_token", "The access token is not valid or expired.")
    if role not in resource.roles:
        return BearerDecision(403, "insufficient_scope", f"This token cannot use {resource.path}.")
    if not resource_match:
        return BearerDecision(401, "invalid_token", "The access token is for a different resource.")
    if resource.required_scope not in scopes:
        return BearerDecision(403, "insufficient_scope", f"This token cannot use {resource.path}.")
    return BearerDecision(200)


def challenge(
    resource: ProtectedResource,
    public_origin: str,
    error: str | None = None,
    description: str | None = None,
) -> str:
    """Return the WWW-Authenticate value of a 401 or 403 response of this endpoint."""
    parts = [
        f'resource_metadata="{resource.metadata_url(public_origin)}"',
        f'scope="{" ".join(resource.challenge_scopes)}"',
    ]
    if error:
        parts.append(f'error="{error}"')
    if description:
        parts.append(f'error_description="{description}"')
    return "Bearer " + ", ".join(parts)
