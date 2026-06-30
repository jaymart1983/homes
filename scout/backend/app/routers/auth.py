"""Authentication: email+password login, optional TOTP 2FA, JWT session cookie.
Enforced only when SCOUT_AUTH_REQUIRED is on (middleware in main.py); endpoints exist
regardless so you can log in + enroll TOTP before flipping the flag."""
from __future__ import annotations

import pyotp
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from ..db import is_up, pool
from ..services import auth as A

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginBody(BaseModel):
    email: str
    password: str
    totp: str | None = None


async def _current(request: Request) -> str | None:
    data = A.read_token(A.token_from_request(request))
    return data.get("sub") if data else None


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
    # On scoutguide.net, scope the cookie to the parent domain so the session is shared with
    # the n8n subdomain (enables n8n SSO). On the tailnet/IP it stays host-only.
    host = request.headers.get("host", "").split(":")[0]
    sg = host.endswith("scoutguide.net")
    response.set_cookie("scout_session", token, httponly=True, max_age=86400 * 30, samesite="lax",
                        domain=".scoutguide.net" if sg else None, secure=sg)
    return {"ok": True, "token": token, "email": u["email"], "totp_enabled": u["totp_enabled"]}


@router.get("/me")
async def me(request: Request):
    email = await _current(request)
    if not email:
        raise HTTPException(401, "not authenticated")
    u = await A.get_user(email)
    return {"email": email, "totp_enabled": bool(u and u["totp_enabled"]),
            "is_admin": bool(u and u["is_admin"]), "auth_required": A.auth_required()}


@router.post("/totp/enroll")
async def totp_enroll(request: Request):
    email = await _current(request)
    if not email:
        raise HTTPException(401, "not authenticated")
    secret = pyotp.random_base32()
    async with pool().acquire() as conn:
        await conn.execute("UPDATE users SET totp_secret=$2, totp_enabled=false WHERE email=$1", email, secret)
    uri = pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name="Scout Guide")
    return {"otpauth": uri, "secret": secret, "qr_svg": _qr_svg(uri)}


def _qr_svg(data: str) -> str:
    """Render a QR code as inline SVG (no PIL/network needed) for the authenticator scan."""
    import qrcode
    import qrcode.image.svg
    img = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=2)
    import io
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue().decode()


class TotpBody(BaseModel):
    code: str


@router.post("/totp/verify")
async def totp_verify(body: TotpBody, request: Request):
    email = await _current(request)
    if not email:
        raise HTTPException(401, "not authenticated")
    u = await A.get_user(email)
    if not u or not u["totp_secret"] or not pyotp.TOTP(u["totp_secret"]).verify(body.code, valid_window=1):
        raise HTTPException(400, "invalid code")
    async with pool().acquire() as conn:
        await conn.execute("UPDATE users SET totp_enabled=true WHERE email=$1", email)
    return {"ok": True, "totp_enabled": True}


@router.post("/logout")
async def logout(response: Response):
    response.delete_cookie("scout_session")
    return {"ok": True}


# ---------- admin: user management ----------
async def _require_admin(request: Request) -> str:
    email = await _current(request)
    if not email or not await A.is_admin(email):
        raise HTTPException(403, "admin only")
    return email


class NewUser(BaseModel):
    email: str
    password: str
    is_admin: bool = False


class PwReset(BaseModel):
    password: str


@router.get("/users")
async def users_list(request: Request):
    await _require_admin(request)
    return {"users": await A.list_users()}


@router.post("/users")
async def users_create(body: NewUser, request: Request):
    await _require_admin(request)
    try:
        await A.create_user(body.email, body.password, body.is_admin)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@router.delete("/users/{email}")
async def users_delete(email: str, request: Request):
    me = await _require_admin(request)
    if email.strip().lower() == me:
        raise HTTPException(400, "you cannot delete your own account")
    try:
        await A.delete_user(email)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@router.post("/users/{email}/password")
async def users_password(email: str, body: PwReset, request: Request):
    await _require_admin(request)
    try:
        await A.set_password(email, body.password)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}
