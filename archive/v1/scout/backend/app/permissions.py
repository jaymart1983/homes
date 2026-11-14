"""Role-based access control.

A role is a named set of permissions and a permission is "<page>:<action>" (see
CATALOG). Every API route states what it needs with need()/need_any(). The SPA reads
the same catalog (GET /auth/roles, /auth/me) to hide pages and buttons, but that is
cosmetic: the route dependencies here are what actually enforce access.

Who gets what:
  * session users → the permissions of their role (users.role → roles.permissions)
  * API tokens    → their coarse scopes mapped onto permissions (perms_for_scopes)
  * auth disabled → everything (SCOUT_AUTH_REQUIRED off = single-user mode)

"*" means every permission. Only the built-in admin role carries it, and can_grant()
stops anyone creating, assigning or editing a role with more access than they hold,
so user and role management can't be used to escalate.
"""
from __future__ import annotations

import time

from fastapi import Depends, HTTPException, Request

from . import db
from .services import auth as A

# page → (label, {action: label}). Dict order is the row order in the roles editor.
CATALOG: dict[str, tuple[str, dict[str, str]]] = {
    "dashboard":     ("Dashboard", {"view": "View"}),
    "map":           ("Map & Window Shop", {"view": "View"}),
    "route":         ("Route planner", {"view": "View & plan routes"}),
    "listings":      ("Listings", {"view": "View"}),
    "camp":          ("Campgrounds", {"view": "View", "watch": "Availability watches",
                                      "manage": "Import & refresh data"}),
    "events":        ("Events", {"view": "View", "manage": "Sources & refresh"}),
    "news":          ("News", {"view": "View", "scan": "Run a news scan"}),
    "research":      ("Research", {"view": "View", "edit": "Create, edit & link", "delete": "Delete"}),
    "invest":        ("Invest", {"view": "View"}),
    "neighborhoods": ("Neighborhoods", {"view": "View"}),
    "explore":       ("Explore", {"view": "View"}),
    "locations":     ("Locations", {"view": "View", "edit": "Add, edit & remove"}),
    "queue":         ("Scrape queue", {"view": "View",
                                       "run": "Run & approve scrapes, solve CAPTCHAs"}),
    "mail":          ("Mail", {"view": "Read the inbox", "send": "Send & reply",
                               "manage": "Move, delete & folders"}),
    "ai":            ("AI features", {"use": "Use AI (spends Anthropic credit)"}),
    "data":          ("Collections & custom pages", {"view": "View", "edit": "Create & edit",
                                                     "delete": "Delete"}),
    "scrapers":      ("Custom scrapers", {"view": "View", "edit": "Create & edit", "run": "Run",
                                          "delete": "Delete"}),
    "automations":   ("Automations (n8n)", {"view": "View",
                                            "edit": "Activate workflows & open the editor (full n8n access)"}),
    "settings":      ("Settings", {"view": "View", "edit": "Change app settings & features"}),
    "admin":         ("Administration", {"users": "Manage users", "roles": "Manage roles",
                                         "secrets": "API keys & secrets", "tokens": "API tokens"}),
}

ALL: frozenset[str] = frozenset(f"{p}:{a}" for p, (_, acts) in CATALOG.items() for a in acts)
VIEW: frozenset[str] = frozenset(p for p in ALL if p.endswith(":view"))
FULL: frozenset[str] = frozenset({"*"})

# API-token scopes (the older, coarser model) expressed as permissions.
_SCOPE_PERMS: dict[str, frozenset[str]] = {
    "read": VIEW,
    "write": frozenset(p for p in ALL if not p.startswith("admin:")),
    "n8n": frozenset({"queue:view", "queue:run", "scrapers:view", "scrapers:run", "news:view",
                      "news:scan", "data:view", "data:edit", "automations:view"}),
}


def perms_for_scopes(scopes) -> frozenset[str]:
    s = set(scopes or ())
    if s & {"admin", "mcp"}:
        return FULL
    out: set[str] = set()
    for scope in s:
        out |= _SCOPE_PERMS.get(scope, frozenset())
    return frozenset(out)


_cache: dict[str, tuple[float, frozenset[str]]] = {}
_TTL = 15.0   # seconds; invalidate() makes role/user edits immediate in this process


async def perms_for_user(email: str | None) -> frozenset[str]:
    if not email or not db.is_up():
        return frozenset()
    key = email.lower()
    now = time.monotonic()
    hit = _cache.get(key)
    if hit and hit[0] > now:
        return hit[1]
    try:
        async with db.pool().acquire() as c:
            perms = await c.fetchval(
                "SELECT r.permissions FROM users u JOIN roles r ON r.name = u.role WHERE u.email = $1",
                key)
    except Exception:  # noqa: BLE001 — e.g. roles table not migrated yet: fail closed
        perms = None
    result = frozenset(perms or ())
    _cache[key] = (now + _TTL, result)
    return result


def invalidate(email: str | None = None) -> None:
    if email:
        _cache.pop(email.lower(), None)
    else:
        _cache.clear()


def has(request: Request, *needs: str, any_of: tuple[str, ...] = ()) -> bool:
    if not A.auth_required():
        return True
    held = getattr(request.state, "perms", frozenset())
    if "*" in held:
        return True
    if not all(n in held for n in needs):
        return False
    return not any_of or any(n in held for n in any_of)


def need(*needs: str, any_of: tuple[str, ...] = ()):
    """Route dependency: every one of `needs`, plus at least one of `any_of` if given."""
    unknown = [n for n in (*needs, *any_of) if n not in ALL]
    if unknown:   # a typo would silently lock a route, so fail loudly at import instead
        raise ValueError(f"unknown permission(s): {unknown}")
    parts = [" + ".join(needs)] if needs else []
    if any_of:
        parts.append("one of " + ", ".join(any_of))
    want = " and ".join(parts)

    async def _dep(request: Request) -> None:
        if not has(request, *needs, any_of=any_of):
            raise HTTPException(403, f"Your role doesn't allow this (needs {want}).")
    return Depends(_dep)


def need_any(*any_of: str):
    return need(any_of=any_of)


def can_grant(actor: frozenset[str], target) -> bool:
    """May someone holding `actor` hand out a role carrying `target`? Only if it is no
    more than they hold themselves; '*' can only come from someone who has '*'."""
    target = set(target or ())
    if "*" in actor:
        return True
    return "*" not in target and target <= actor


def normalize(perms) -> list[str]:
    """Validate against the catalog; every action implies its page's view."""
    out: set[str] = set()
    for p in perms or ():
        if p not in ALL:
            raise ValueError(f"unknown permission: {p}")
        out.add(p)
        view = p.split(":", 1)[0] + ":view"
        if view in ALL:
            out.add(view)
    return sorted(out)


def catalog_json() -> list[dict]:
    return [{"page": page, "label": label,
             "actions": [{"key": a, "label": al} for a, al in acts.items()]}
            for page, (label, acts) in CATALOG.items()]
