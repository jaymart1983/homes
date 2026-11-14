"""Authentication: email+password login, optional TOTP 2FA, JWT session cookie, and
user/role administration.

Login is enforced only when SCOUT_AUTH_REQUIRED is on (middleware in main.py). What a
signed-in user may do is decided by their role (app/permissions.py). The admin routes
here also refuse to hand out more power than the caller holds, so user and role
management can't be used to escalate access."""
from __future__ import annotations

import re

import pyotp
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from .. import permissions as P
from ..db import is_up, pool
from ..permissions import need, need_any
from ..services import auth as A

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginBody(BaseModel):
    email: str
    password: str
    totp: str | None = None


async def _current(request: Request) -> str | None:
    data = A.read_token(A.token_from_request(request))
    return data.get("sub") if data else None


async def _require_login(request: Request) -> str:
    email = await _current(request)
    if not email:
        raise HTTPException(401, "not authenticated")
    return email


def _cookie_domain(request: Request) -> str | None:
    # On scoutguide.net the session cookie is scoped to the parent domain so it's shared
    # with the n8n subdomain (n8n SSO); on the tailnet/IP it stays host-only.
    host = request.headers.get("host", "").split(":")[0]
    return ".scoutguide.net" if host.endswith("scoutguide.net") else None


@router.post("/login")
async def login(body: LoginBody, request: Request, response: Response):
    if not is_up():
        raise HTTPException(503, "database unavailable")
    u = await A.get_user(body.email)
    if not u or not A.verify_pw(body.password, u["pw_hash"]):
        raise HTTPException(401, "invalid credentials")
    if u["totp_enabled"]:
        if not body.totp or not pyotp.TOTP(u["totp_secret"]).verify(body.totp, valid_window=1):
            raise HTTPException(401, "TOTP code required or invalid")
    token = A.make_token(u["email"])
    domain = _cookie_domain(request)
    response.set_cookie("scout_session", token, httponly=True, max_age=86400 * 30, samesite="lax",
                        domain=domain, secure=bool(domain))
    return {"ok": True, "token": token, "email": u["email"], "totp_enabled": u["totp_enabled"]}


@router.get("/me")
async def me(request: Request):
    email = await _require_login(request)
    u = await A.get_user(email)
    if not u:
        raise HTTPException(401, "this account no longer exists")
    role = await A.get_role(u["role"])
    return {"email": email, "role": u["role"], "role_label": role["label"] if role else u["role"],
            "is_admin": u["role"] == "admin", "permissions": sorted(await P.perms_for_user(email)),
            "totp_enabled": bool(u["totp_enabled"]),
            "created_at": u["created_at"].isoformat() if u["created_at"] else None,
            "auth_required": A.auth_required()}


class OwnPassword(BaseModel):
    current_password: str
    new_password: str


@router.post("/me/password")
async def change_my_password(body: OwnPassword, request: Request):
    email = await _require_login(request)
    try:
        await A.change_own_password(email, body.current_password, body.new_password)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@router.post("/totp/enroll")
async def totp_enroll(request: Request):
    email = await _require_login(request)
    secret = pyotp.random_base32()
    async with pool().acquire() as conn:
        await conn.execute("UPDATE users SET totp_secret=$2, totp_enabled=false WHERE email=$1", email, secret)
    uri = pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name="Scout Guide")
    return {"otpauth": uri, "secret": secret, "qr_svg": _qr_svg(uri)}


def _qr_svg(data: str) -> str:
    """Render a QR code as inline SVG (no PIL/network needed) for the authenticator scan."""
    import io

    import qrcode
    import qrcode.image.svg
    img = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=2)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue().decode()


class TotpBody(BaseModel):
    code: str


@router.post("/totp/verify")
async def totp_verify(body: TotpBody, request: Request):
    email = await _require_login(request)
    u = await A.get_user(email)
    if not u or not u["totp_secret"] or not pyotp.TOTP(u["totp_secret"]).verify(body.code, valid_window=1):
        raise HTTPException(400, "invalid code")
    async with pool().acquire() as conn:
        await conn.execute("UPDATE users SET totp_enabled=true WHERE email=$1", email)
    return {"ok": True, "totp_enabled": True}


class TotpOff(BaseModel):
    password: str
    code: str = ""


@router.post("/totp/disable")
async def totp_disable(body: TotpOff, request: Request):
    email = await _require_login(request)
    u = await A.get_user(email)
    if not u or not A.verify_pw(body.password, u["pw_hash"]):
        raise HTTPException(400, "password is incorrect")
    if u["totp_enabled"] and not pyotp.TOTP(u["totp_secret"]).verify(body.code, valid_window=1):
        raise HTTPException(400, "invalid 2FA code")
    await A.disable_totp(email)
    return {"ok": True, "totp_enabled": False}


@router.post("/logout")
async def logout(request: Request, response: Response):
    # Must name the same domain the cookie was set with, or the browser keeps it.
    response.delete_cookie("scout_session", domain=_cookie_domain(request))
    return {"ok": True}


# ---------- administration: users & roles ----------
def _actor_perms(request: Request) -> frozenset[str]:
    return P.FULL if not A.auth_required() else getattr(request.state, "perms", frozenset())


async def _guard_grant(request: Request, role_name: str) -> dict:
    """Refuse to create, assign or manage at a role with more access than your own."""
    role = await A.get_role(role_name)
    if not role:
        raise HTTPException(400, f"no such role: {role_name}")
    if not P.can_grant(_actor_perms(request), set(role["permissions"])):
        raise HTTPException(403, "You can't grant or manage a role with more access than your own.")
    return role


async def _guard_target(request: Request, email: str):
    """Managing a user (password reset, role change, removal) counts as holding their power."""
    u = await A.get_user(email)
    if not u:
        raise HTTPException(404, "no such user")
    await _guard_grant(request, u["role"])
    return u


class NewUser(BaseModel):
    email: str
    password: str
    role: str | None = None
    is_admin: bool = False     # legacy clients: same as role="admin"


class PwReset(BaseModel):
    password: str


class RoleAssign(BaseModel):
    role: str


@router.get("/users", dependencies=[need("admin:users")])
async def users_list():
    return {"users": await A.list_users()}


@router.post("/users", dependencies=[need("admin:users")])
async def users_create(body: NewUser, request: Request):
    role = body.role or ("admin" if body.is_admin else "member")
    await _guard_grant(request, role)
    try:
        await A.create_user(body.email, body.password, role=role)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@router.delete("/users/{email}", dependencies=[need("admin:users")])
async def users_delete(email: str, request: Request):
    actor = (getattr(request.state, "principal", None) or "").lower()
    if email.strip().lower() == actor:
        raise HTTPException(400, "you cannot delete your own account")
    await _guard_target(request, email)
    try:
        await A.delete_user(email)
    except ValueError as e:
        raise HTTPException(400, str(e))
    P.invalidate(email)
    return {"ok": True}


@router.post("/users/{email}/password", dependencies=[need("admin:users")])
async def users_password(email: str, body: PwReset, request: Request):
    await _guard_target(request, email)
    try:
        await A.set_password(email, body.password)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@router.put("/users/{email}/role", dependencies=[need("admin:users")])
async def users_role(email: str, body: RoleAssign, request: Request):
    await _guard_target(request, email)      # may you manage this person at all?
    await _guard_grant(request, body.role)   # and hand them this role?
    try:
        await A.set_role(email, body.role)
    except ValueError as e:
        raise HTTPException(400, str(e))
    P.invalidate(email)
    return {"ok": True}


_ROLE_NAME = re.compile(r"^[a-z][a-z0-9-]{1,30}$")


class RoleBody(BaseModel):
    name: str | None = None
    label: str
    description: str = ""
    permissions: list[str] = []


def _clean(perms: list[str], request: Request) -> list[str]:
    try:
        perms = P.normalize(perms)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not P.can_grant(_actor_perms(request), set(perms)):
        raise HTTPException(403, "A role can't have more access than your own.")
    return perms


@router.get("/roles", dependencies=[need_any("admin:roles", "admin:users")])
async def roles_list():
    return {"catalog": P.catalog_json(), "roles": await A.list_roles()}


@router.post("/roles", dependencies=[need("admin:roles")])
async def roles_create(body: RoleBody, request: Request):
    name = (body.name or "").strip().lower()
    if not _ROLE_NAME.match(name):
        raise HTTPException(400, "Role id: 2–31 characters — lowercase letters, digits and dashes, "
                                 "starting with a letter.")
    perms = _clean(body.permissions, request)
    try:
        await A.create_role(name, body.label.strip() or name, body.description.strip(), perms)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "name": name}


@router.put("/roles/{name}", dependencies=[need("admin:roles")])
async def roles_update(name: str, body: RoleBody, request: Request):
    if name == "admin":
        raise HTTPException(400, "The admin role always has full access and can't be edited.")
    await _guard_grant(request, name)        # can't edit a role more powerful than yours
    perms = _clean(body.permissions, request)
    try:
        await A.update_role(name, body.label.strip() or name, body.description.strip(), perms)
    except ValueError as e:
        raise HTTPException(400, str(e))
    P.invalidate()
    return {"ok": True}


@router.delete("/roles/{name}", dependencies=[need("admin:roles")])
async def roles_delete(name: str, request: Request, reassign: str | None = None):
    await _guard_grant(request, name)
    if reassign:
        await _guard_grant(request, reassign)
    try:
        moved = await A.delete_role(name, reassign)
    except ValueError as e:
        raise HTTPException(400, str(e))
    P.invalidate()
    return {"ok": True, "reassigned": moved}
