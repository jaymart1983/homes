"""n8n integration — call the n8n public REST API (/api/v1) with the key from the secret
store, and trigger n8n webhooks (backend → n8n). Mirrors the services/ntfy.py style."""
from __future__ import annotations

import os

import httpx

from . import secrets as _secrets

_BASE = os.environ.get("N8N_BASE_URL", "http://n8n:5678")


async def _key() -> str | None:
    return await _secrets.get_secret("n8n_api")


async def is_configured() -> bool:
    return bool(await _key())


async def _api(method: str, path: str, **kw):
    key = await _key()
    if not key:
        raise RuntimeError("n8n_api key not set (Settings → Integrations → n8n)")
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.request(method, f"{_BASE}/api/v1{path}",
                            headers={"X-N8N-API-KEY": key}, **kw)
    r.raise_for_status()
    return r.json() if r.content else {}


async def list_workflows() -> list[dict]:
    data = (await _api("GET", "/workflows")).get("data", [])
    return [{"id": w.get("id"), "name": w.get("name"), "active": w.get("active"),
             "updatedAt": w.get("updatedAt")} for w in data]


async def get_workflow(wid: str) -> dict:
    return await _api("GET", f"/workflows/{wid}")


async def create_workflow(workflow: dict) -> dict:
    return await _api("POST", "/workflows", json=workflow)


async def update_workflow(wid: str, workflow: dict) -> dict:
    return await _api("PUT", f"/workflows/{wid}", json=workflow)


async def set_active(wid: str, active: bool = True) -> dict:
    return await _api("POST", f"/workflows/{wid}/{'activate' if active else 'deactivate'}")


async def delete_workflow(wid: str) -> dict:
    return await _api("DELETE", f"/workflows/{wid}")


async def trigger_webhook(path: str, payload: dict | None = None, method: str = "POST") -> dict:
    """Fire an n8n webhook (backend → n8n flow). Non-fatal."""
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.request(method, f"{_BASE}/webhook/{path.lstrip('/')}", json=payload or {})
        return {"status": r.status_code, "body": r.text[:2000]}
    except Exception as e:  # noqa: BLE001
        return {"status": 0, "error": str(e)[:200]}
