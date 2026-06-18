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
async def login(body: LoginBody, response: Response):
    if not is_up():
        raise HTTPException(503, "database unavailable")
    u = await A.get_user(body.email)
    if not u or not A.verify_pw(body.password, u["pw_hash"]):
        raise HTTPException(401, "invalid credentials")
    if u["totp_enabled"]:
        if not body.totp or not pyotp.TOTP(u["totp_secret"]).verify(body.totp, valid_window=1):
            raise HTTPException(401, "TOTP code required or invalid")
    token = A.make_token(u["email"])
    response.set_cookie("scout_session", token, httponly=True, max_age=86400 * 30, samesite="lax")
    return {"ok": True, "token": token, "email": u["email"], "totp_enabled": u["totp_enabled"]}


@router.get("/me")
async def me(request: Request):
    email = await _current(request)
    if not email:
        raise HTTPException(401, "not authenticated")
    u = await A.get_user(email)
    return {"email": email, "totp_enabled": bool(u and u["totp_enabled"]), "auth_required": A.auth_required()}


@router.post("/totp/enroll")
async def totp_enroll(request: Request):
    email = await _current(request)
    if not email:
        raise HTTPException(401, "not authenticated")
    secret = pyotp.random_base32()
    async with pool().acquire() as conn:
        await conn.execute("UPDATE users SET totp_secret=$2, totp_enabled=false WHERE email=$1", email, secret)
    uri = pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name="Scout")
    return {"otpauth": uri, "secret": secret}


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
