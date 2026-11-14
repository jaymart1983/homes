"""In-app email client API: folders, read (HTML/headers), move, send."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..permissions import need
from ..services import mail as M

router = APIRouter(prefix="/mail", tags=["mail"])


class SendBody(BaseModel):
    to: str
    subject: str = ""
    body: str = ""


class FolderBody(BaseModel):
    name: str


class MoveBody(BaseModel):
    folder: str


@router.get("/status", dependencies=[need("mail:view")])
async def status():
    return {"configured": M.is_configured(), "can_send": await M.can_send(),
            "via": await M.send_method(), "address": M._cfg()["from"]}


@router.get("/folders", dependencies=[need("mail:view")])
async def folders():
    if not M.is_configured():
        return {"system": [], "custom": [], "counts": {}}
    return await M.list_folders()


@router.post("/folders", dependencies=[need("mail:manage")])
async def folder_create(body: FolderBody):
    try:
        await M.create_folder(body.name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@router.delete("/folders/{name}", dependencies=[need("mail:manage")])
async def folder_delete(name: str):
    try:
        await M.delete_folder(name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@router.get("/messages", dependencies=[need("mail:view")])
async def messages(folder: str = "inbox", limit: int = 300):
    if not M.is_configured():
        return {"configured": False, "messages": []}
    return {"configured": True, "messages": await M.list_messages(folder, limit)}


@router.get("/unread", dependencies=[need("mail:view")])
async def unread():
    if not M.is_configured():
        return {"count": 0}
    try:
        return {"count": await M.unread_count()}
    except Exception:
        return {"count": 0}


@router.get("/messages/{mid}", dependencies=[need("mail:view")])
async def message(mid: int):
    row = await M.get_message(mid)
    if not row:
        raise HTTPException(404, "message not found")
    return row


@router.get("/messages/{mid}/headers", dependencies=[need("mail:view")])
async def headers(mid: int):
    return {"headers": await M.message_headers(mid)}


@router.post("/messages/{mid}/move", dependencies=[need("mail:manage")])
async def move(mid: int, body: MoveBody):
    await M.move_message(mid, body.folder)
    return {"ok": True}


@router.delete("/messages/{mid}", dependencies=[need("mail:manage")])
async def delete(mid: int, hard: bool = False):
    await M.delete_message(mid, hard=hard)
    return {"ok": True}


@router.post("/trash/empty", dependencies=[need("mail:manage")])
async def trash_empty():
    await M.empty_trash()
    return {"ok": True}


@router.post("/send", dependencies=[need("mail:send")])
async def send(body: SendBody):
    if not body.to.strip():
        raise HTTPException(400, "recipient required")
    try:
        return await M.send_mail(body.to.strip(), body.subject, body.body)
    except RuntimeError as e:
        if str(e) == "no_sender":
            raise HTTPException(400, "No sender configured (add a Resend key in Settings → Integrations, or DKIM).")
        raise HTTPException(502, str(e))
