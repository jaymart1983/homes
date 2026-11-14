"""Scout MCP server — lets Claude Desktop (and other MCP clients) operate the app.

Mounted in FastAPI at /mcp (Streamable HTTP). Every request must present a Bearer API
token with the 'mcp' scope (enforced by _BearerAuth). Tools reuse existing services/db
in-process. Collection/page/scraper/n8n tools are registered by their own phases.
"""
from __future__ import annotations

import datetime
import json
import os
import pathlib
import subprocess
import tempfile

from mcp.server.fastmcp import FastMCP

from . import db
from .services import auth as _auth

mcp = FastMCP("scout", stateless_http=True, streamable_http_path="/")

_WEB = pathlib.Path(__file__).parent / "web"


# ---------------- data reads ----------------
@mcp.tool()
async def dashboard_summary() -> dict:
    """High-level counts: listings, campgrounds, events, active scrape-queue jobs."""
    if not db.is_up():
        return {"error": "database unavailable"}
    async with db.pool().acquire() as c:
        return {
            "listings": await c.fetchval("SELECT count(*) FROM listings"),
            "campgrounds": await c.fetchval("SELECT count(*) FROM campgrounds"),
            "events": await c.fetchval("SELECT count(*) FROM events"),
            "scrape_queue_active": await c.fetchval(
                "SELECT count(*) FROM scrape_queue WHERE status IN ('queued','running')"),
        }


@mcp.tool()
async def db_query(sql: str, limit: int = 100) -> list[dict]:
    """Run a READ-ONLY SELECT query and return rows (only a single SELECT is allowed)."""
    s = (sql or "").strip().rstrip(";")
    low = s.lower()
    if not low.startswith("select") or ";" in s:
        return [{"error": "only a single SELECT statement is allowed"}]
    if " limit " not in low:
        s += f" LIMIT {int(limit)}"
    async with db.pool().acquire() as c:
        rows = await c.fetch(s)
    return [dict(r) for r in rows][: int(limit)]


@mcp.tool()
async def search_listings(q: str = "", limit: int = 20) -> list[dict]:
    """Search listings by free text on address; returns key fields."""
    async with db.pool().acquire() as c:
        rows = await c.fetch(
            "SELECT id,address,price,beds,baths,sqft,status FROM listings "
            "WHERE ($1='' OR address ILIKE '%'||$1||'%') "
            "ORDER BY last_seen DESC NULLS LAST LIMIT $2", q, int(limit))
    return [dict(r) for r in rows]


# ---------------- scrape control ----------------
@mcp.tool()
async def enqueue_scrape(kind: str, location: str = "", params: dict | None = None,
                         priority: int = 100) -> dict:
    """Queue a scrape job (kind e.g. 'realestate','events','campgrounds_osm')."""
    from . import scheduler
    async with db.pool().acquire() as c:
        await scheduler.enqueue(c, kind, location=location or None, params=params or {},
                                priority=int(priority))
    return {"queued": True, "kind": kind, "location": location}


@mcp.tool()
async def scrape_queue_status(limit: int = 20) -> list[dict]:
    """Recent scrape-queue entries with status/errors."""
    async with db.pool().acquire() as c:
        rows = await c.fetch(
            "SELECT id,kind,location,status,priority,attempts,last_error "
            "FROM scrape_queue ORDER BY updated_at DESC LIMIT $1", int(limit))
    return [dict(r) for r in rows]


# ---------------- settings / secrets / notify ----------------
@mcp.tool()
async def get_setting(key: str) -> dict:
    """Read an app setting (JSONB KV)."""
    async with db.pool().acquire() as c:
        v = await c.fetchval("SELECT value FROM app_settings WHERE key=$1", key)
    return {"key": key, "value": json.loads(v) if isinstance(v, str) else v}


@mcp.tool()
async def set_setting(key: str, value: dict) -> dict:
    """Write an app setting (JSONB KV)."""
    async with db.pool().acquire() as c:
        await c.execute(
            "INSERT INTO app_settings(key,value,updated_at) VALUES($1,$2,now()) "
            "ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value, updated_at=now()",
            key, json.dumps(value))
    return {"ok": True}


@mcp.tool()
async def list_secrets() -> list[str]:
    """List which integration secrets are set (names only; never values)."""
    from .services import secrets as S
    return await S.list_names()


@mcp.tool()
async def set_secret(name: str, value: str, part: str = "key") -> dict:
    """Store an encrypted integration secret (part 'key' or 'secret')."""
    from .services import secrets as S
    await S.set_secret(name, value, part)
    return {"ok": True}


@mcp.tool()
async def send_notification(title: str, message: str) -> dict:
    """Send a push notification to the Scout alerts topic."""
    from .config import settings
    from .services import ntfy
    ok = await ntfy.push(settings.ntfy_topic_alerts, title, message)
    return {"sent": bool(ok)}


# ---------------- dynamic collections ----------------
@mcp.tool()
async def list_collections() -> list[dict]:
    """List dynamic collections (runtime-defined data types) with field schema + record counts."""
    from .services import collections as C
    return await C.list_collections()


@mcp.tool()
async def create_collection(name: str, label: str = "", fields: list | None = None) -> dict:
    """Define a new collection. fields = [{key,type,required?,label?,options?}], type in
    string/number/bool/date/text/select/geo/ref. A 'geo' field enables map/near queries."""
    from .services import collections as C
    return await C.create_collection(name, label, fields or [])


@mcp.tool()
async def delete_collection(name: str) -> dict:
    """Delete a collection and all its records."""
    from .services import collections as C
    await C.delete_collection(name)
    return {"ok": True}


@mcp.tool()
async def create_record(collection: str, data: dict) -> dict:
    """Add a record to a collection (data validated against the collection's fields)."""
    from .services import collections as C
    return await C.create_record(collection, data)


@mcp.tool()
async def query_records(collection: str, filter: dict | None = None, near: list | None = None,
                        limit: int = 50) -> list[dict]:
    """List records in a collection. filter = exact JSONB match (e.g. {"status":"new"});
    near = [lat, lng, radius_meters] for a spatial search."""
    from .services import collections as C
    near_t = tuple(near) if near and len(near) == 3 else None
    return await C.query_records(collection, filter, near_t, limit)


@mcp.tool()
async def update_record(collection: str, record_id: int, data: dict) -> dict:
    """Replace a record's data."""
    from .services import collections as C
    r = await C.update_record(collection, record_id, data)
    return r or {"error": "record not found"}


@mcp.tool()
async def delete_record(collection: str, record_id: int) -> dict:
    """Delete a record."""
    from .services import collections as C
    await C.delete_record(collection, record_id)
    return {"ok": True}


# ---------------- scraper authoring (registry) ----------------
@mcp.tool()
async def list_scrapers() -> list[dict]:
    """List declarative scrapers (spec + last run status)."""
    from .services import scrapers as S
    return await S.list_scrapers()


@mcp.tool()
async def create_scraper(name: str, url: str, fields: list, label: str = "",
                         row_selector: str | None = None, wait_ms: int = 0,
                         target_collection: str | None = None,
                         schedule_seconds: int | None = None, enabled: bool = True) -> dict:
    """Define/update a scraper. fields=[{key, selector, kind:css|attr|og, attr?}]; row_selector
    gives one row per matching element; results are written into target_collection (auto-created)."""
    from .services import scrapers as S
    return await S.upsert_scraper(name, label, url, row_selector, fields, wait_ms,
                                  target_collection, schedule_seconds, enabled)


@mcp.tool()
async def run_scraper(name: str) -> dict:
    """Run a registry scraper now (stealth fetch + extract → target collection)."""
    from .services import scrapers as S
    return await S.run_scraper(name)


@mcp.tool()
async def delete_scraper(name: str) -> dict:
    """Delete a scraper."""
    from .services import scrapers as S
    await S.delete_scraper(name)
    return {"ok": True}


# ---------------- n8n workflow management ----------------
@mcp.tool()
async def list_workflows() -> list[dict]:
    """List n8n workflows (id, name, active)."""
    from .services import n8n as N
    return await N.list_workflows()


@mcp.tool()
async def get_workflow(workflow_id: str) -> dict:
    """Get one n8n workflow's full definition (nodes + connections)."""
    from .services import n8n as N
    return await N.get_workflow(workflow_id)


@mcp.tool()
async def create_workflow(workflow: dict) -> dict:
    """Create an n8n workflow from a full definition {name, nodes, connections, settings}."""
    from .services import n8n as N
    return await N.create_workflow(workflow)


@mcp.tool()
async def update_workflow(workflow_id: str, workflow: dict) -> dict:
    """Replace an n8n workflow's definition."""
    from .services import n8n as N
    return await N.update_workflow(workflow_id, workflow)


@mcp.tool()
async def activate_workflow(workflow_id: str, active: bool = True) -> dict:
    """Activate (or deactivate) an n8n workflow so its triggers run."""
    from .services import n8n as N
    return await N.set_active(workflow_id, active)


@mcp.tool()
async def delete_workflow(workflow_id: str) -> dict:
    """Delete an n8n workflow."""
    from .services import n8n as N
    return await N.delete_workflow(workflow_id)


@mcp.tool()
async def trigger_n8n_webhook(path: str, payload: dict | None = None) -> dict:
    """Fire an n8n webhook by its path (e.g. 'scout-listings'), passing an optional JSON payload."""
    from .services import n8n as N
    return await N.trigger_webhook(path, payload)


# ---------------- pages (registry → SPA tabs) ----------------
@mcp.tool()
async def list_pages() -> list[dict]:
    """List registry pages (each becomes a tab in the web UI)."""
    from .services import pages as P
    return await P.list_pages(include_disabled=True)


@mcp.tool()
async def create_page(slug: str, title: str, type: str = "collection", spec: dict | None = None,
                      icon: str = "", enabled: bool = True, sort: int = 100) -> dict:
    """Create/update a UI page. type='collection' (spec={collection, view:'table'|'cards',
    columns?}) renders a collection; type='webhook' (spec={url, method?, mode:'json'|'embed_html'})
    renders data/HTML from an n8n webhook. Appears as a new tab with the site CSS, no redeploy."""
    from .services import pages as P
    return await P.upsert_page(slug, title, icon, type, spec or {}, enabled, sort)


@mcp.tool()
async def delete_page(slug: str) -> dict:
    """Remove a UI page."""
    from .services import pages as P
    await P.delete_page(slug)
    return {"ok": True}


# ---------------- web-file editing (admin power tool; live, no rebuild) ----------------
def _safe_web(name: str) -> pathlib.Path | None:
    p = (_WEB / name).resolve()
    return p if str(p).startswith(str(_WEB.resolve()) + os.sep) else None


@mcp.tool()
async def list_web_files() -> list[str]:
    """List the editable live SPA files."""
    return sorted(p.name for p in _WEB.iterdir() if p.is_file())


@mcp.tool()
async def read_web_file(name: str) -> str:
    """Read a live SPA file (index.html, app.js, style.css, version.json, ...)."""
    p = _safe_web(name)
    if not p:
        return "error: path escapes web dir"
    if not p.is_file():
        return "error: not found"
    return p.read_text()


@mcp.tool()
async def write_web_file(name: str, content: str) -> dict:
    """Overwrite a live SPA file (instant, no rebuild). Auto-backs-up the prior version to
    web/.bak/ and validates JS/JSON before writing."""
    p = _safe_web(name)
    if not p:
        return {"error": "path escapes web dir"}
    if name.endswith(".js"):
        tf = tempfile.NamedTemporaryFile("w", suffix=".js", delete=False)
        tf.write(content)
        tf.close()
        try:
            r = subprocess.run(["node", "--check", tf.name], capture_output=True, text=True, timeout=20)
            if r.returncode != 0:
                return {"error": "JS syntax error", "detail": r.stderr[:400]}
        except FileNotFoundError:
            pass  # node not present in container — rely on backup + caller
        finally:
            os.unlink(tf.name)
    if name.endswith(".json"):
        try:
            json.loads(content)
        except Exception as e:  # noqa: BLE001
            return {"error": "invalid JSON", "detail": str(e)[:200]}
    if p.is_file():
        bak = _WEB / ".bak"
        bak.mkdir(exist_ok=True)
        ts = datetime.datetime.utcnow().strftime("%Y%m%d-%H%M%S")
        (bak / f"{name}.{ts}").write_text(p.read_text())
    p.write_text(content)
    return {"ok": True, "bytes": len(content)}


# ---------------- ASGI app + bearer auth ----------------
mcp_app = mcp.streamable_http_app()  # creates the session manager (run it in the lifespan)


class _BearerAuth:
    """ASGI wrapper requiring a Bearer API token with the 'mcp' scope."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        hdrs = dict(scope.get("headers") or [])
        auth = hdrs.get(b"authorization", b"").decode()
        secret = auth[7:] if auth[:7].lower() == "bearer " else None
        principal = await _auth.verify_api_token(secret)
        if not principal or "mcp" not in (principal.get("scopes") or []):
            body = b'{"error":"unauthorized: an mcp-scoped API token is required"}'
            await send({"type": "http.response.start", "status": 401,
                        "headers": [(b"content-type", b"application/json"),
                                    (b"content-length", str(len(body)).encode())]})
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


mcp_asgi = _BearerAuth(mcp_app)
