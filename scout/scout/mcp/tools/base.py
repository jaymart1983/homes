"""Shared parts of the /mcp tools (PLAN.md sections 7.2, 7.5 and 4.4). Work package MCP-02.

Each read tool uses run_tool(). run_tool() does these steps for each call:
1. It gets the caller and the pools of the current /mcp request.
2. It runs the tool body in one transaction on the app pool.
3. It sends the result through the MCP output filter (no portal URL, photos only on request).
4. It cuts the result to MAX_ROWS rows and about MAX_RESULT_BYTES bytes, and gives a cursor for the rest.
5. It writes exactly one ops.mcp_call row. The row holds no free text from the arguments.

ScoutMcpServer writes the ops.mcp_call row for a call that fails before the tool body runs
(an unknown tool or arguments that fail the schema check).
"""

from __future__ import annotations

import base64
import contextvars
import hashlib
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, Field, ValidationError, WithJsonSchema, model_validator

from scout.api import photos
from scout.api.config import Settings
from scout.api.db import Pools
from scout.auth import oauth_config as cfg
from scout.auth.oauth_store import Caller
from scout.core import links
from scout.core import plan_notes as pn
from scout.mcp import output_filter

log = logging.getLogger("scout.mcp.tools")

MAX_ROWS = 50
DEFAULT_ROWS = 20
MAX_RESULT_BYTES = 50_000
DEFAULT_RADIUS_M = 2_000
MAX_RADIUS_M = 50_000
LONG_TEXT_CUT = 1_000

_TOOL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


# Request context ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RequestContext:
    """The caller and the app resources of one /mcp request."""

    caller: Caller
    pools: Pools
    settings: Settings
    img_proxy: photos.ProxyConfig = field(default_factory=lambda: photos.ProxyConfig(key=None))
    endpoint: str = "mcp"

    @property
    def origin(self) -> str:
        """Return the public origin of the app with no slash at the end."""
        return cfg.issuer(self.settings.public_origin)


request_var: contextvars.ContextVar[RequestContext | None] = contextvars.ContextVar(
    "scout_mcp_request", default=None
)


def current() -> RequestContext:
    """Return the context of the current /mcp request. Raise when a tool runs outside a request."""
    ctx = request_var.get()
    if ctx is None:
        raise RuntimeError("The tool ran outside an authenticated /mcp request.")
    return ctx


# Errors ---------------------------------------------------------------------------------------------


class ToolInputError(Exception):
    """The arguments are not usable. The call ends with status refused and this code.

    The message goes to the AI client. The code goes to ops.mcp_call. The code is a constant, never text
    from the arguments.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        if not _TOOL_NAME_RE.fullmatch(code):
            code = "invalid_argument"
        self.code = code
        self.message = message


# Annotations and the location argument -----------------------------------------------------------


def read_annotations(title: str) -> ToolAnnotations:
    """Return the annotations of a read tool: read only, closed world (PLAN.md section 7.6 item 3)."""
    return ToolAnnotations(
        title=title,
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    )


class Location(BaseModel):
    """The common location argument of each read tool (PLAN.md section 7.2)."""

    model_config = ConfigDict(extra="forbid")

    lat: float | None = Field(default=None, ge=-90, le=90)
    lon: float | None = Field(default=None, ge=-180, le=180)
    radius_m: int | None = Field(default=None, ge=1, le=MAX_RADIUS_M)
    area: str | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def _check(self) -> Location:
        if (self.lat is None) != (self.lon is None):
            raise ValueError("Give lat and lon together.")
        if self.lat is None and self.area is None:
            raise ValueError("Give lat and lon, or area.")
        if self.radius_m is not None and self.lat is None:
            raise ValueError("radius_m needs lat and lon.")
        return self


# The schema is inline (no $ref), because some AI clients do not follow $ref in a tool schema.
LOCATION_SCHEMA: dict[str, Any] = {
    "anyOf": [
        {
            "type": "object",
            "description": (
                "Optional location. Give lat and lon (with radius_m, default 2000, 50000 or less), "
                "or give area (an area name or slug, for example 'Millcreek' or 'ut-millcreek')."
            ),
            "properties": {
                "lat": {"type": "number", "minimum": -90, "maximum": 90},
                "lon": {"type": "number", "minimum": -180, "maximum": 180},
                "radius_m": {"type": "integer", "minimum": 1, "maximum": MAX_RADIUS_M},
                "area": {"type": "string", "minLength": 1, "maxLength": 100},
            },
            "additionalProperties": False,
        },
        {"type": "null"},
    ],
    "default": None,
}

LocationArg = Annotated[Location | None, WithJsonSchema(LOCATION_SCHEMA)]
CursorArg = Annotated[
    str | None,
    Field(max_length=300, description="Cursor from next_cursor of the last result."),
]
LimitArg = Annotated[int, Field(ge=1, le=MAX_ROWS, description="Rows in one page, 50 or fewer.")]
PhotosArg = Annotated[
    bool,
    Field(
        description="Set true to get 6 or fewer photo links for each listing that passes the photo filter.",
    ),
]

LOCATION_IGNORED = "This tool does not filter by location."

_KIND_ORDER = "ARRAY['city','township','neighborhood','county','zip','district','region','group','custom']"
_AREA_SUFFIX_RE = re.compile(r",?\s+(ut|utah|id|idaho)\.?$", re.IGNORECASE)


@dataclass(frozen=True)
class Place:
    """A resolved location. Either a point with a radius, or an area."""

    lat: float | None = None
    lon: float | None = None
    radius_m: int | None = None
    area_id: int | None = None
    area_slug: str | None = None
    area_name: str | None = None

    @property
    def is_point(self) -> bool:
        return self.lat is not None

    def params(self) -> dict[str, Any]:
        """Return the SQL parameters of the filter and the distance expressions."""
        return {
            "loc_lat": self.lat,
            "loc_lon": self.lon,
            "loc_radius": self.radius_m,
            "loc_area": self.area_id,
        }

    def where(self, column: str) -> str:
        """Return a SQL condition for a geography column. The column name is a constant of the caller."""
        if self.is_point:
            return (
                f"ST_DWithin({column}, ST_SetSRID(ST_MakePoint(%(loc_lon)s, %(loc_lat)s), 4326)::geography,"
                " %(loc_radius)s)"
            )
        return f"ST_Covers((SELECT a.geom FROM core.area a WHERE a.id = %(loc_area)s), {column})"  # noqa: S608

    def distance(self, column: str) -> str:
        """Return a SQL distance expression in meters, or NULL for an area."""
        if self.is_point:
            return (
                f"ST_Distance({column}, ST_SetSRID(ST_MakePoint(%(loc_lon)s, %(loc_lat)s), 4326)::geography)"
            )
        return "NULL::float8"

    def as_dict(self, origin: str) -> dict[str, Any]:
        """Return the location that the tool used, for the result."""
        if self.is_point:
            return {
                "lat": self.lat,
                "lon": self.lon,
                "radius_m": self.radius_m,
                "map_url": links.map_url(
                    center=(self.lat, self.lon),  # type: ignore[arg-type]
                    zoom=links.zoom_for_radius(self.radius_m or DEFAULT_RADIUS_M),
                    origin=origin,
                ),
            }
        return {
            "area": self.area_name,
            "area_slug": self.area_slug,
            "scout_url": links.area_url(self.area_slug or "", origin),
        }


async def resolve_area(conn: AsyncConnection, text: str) -> dict[str, Any]:
    """Find one area by slug, id or name.

    Raise ToolInputError with 5 or fewer candidates when no area matches.
    """
    value = text.strip()
    name = _AREA_SUFFIX_RE.sub("", value).strip() or value
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            SELECT id, slug, name, kind, region FROM core.area
             WHERE slug = lower(%(v)s) OR lower(name) = lower(%(v)s) OR lower(name) = lower(%(n)s)
                OR id = %(id)s
             ORDER BY (slug = lower(%(v)s)) DESC, is_rule_area,
                      array_position({_KIND_ORDER}, kind), id
             LIMIT 1
            """,  # noqa: S608 - _KIND_ORDER is a constant. Values are bound.
            {"v": value, "n": name, "id": int(value) if value.isdigit() and len(value) <= 9 else None},
        )
        row = await cur.fetchone()
        if row is not None:
            return row
        await cur.execute(
            """
            SELECT slug, name FROM core.area
             WHERE NOT is_rule_area
             ORDER BY public.similarity(lower(name), lower(%(n)s)) DESC, id
             LIMIT 5
            """,
            {"n": name},
        )
        options = await cur.fetchall()
    names = ", ".join(f"{o['name']} ({o['slug']})" for o in options)
    raise ToolInputError(
        "unknown_area",
        f"Scout has no area with that name. Use one of these names or slugs: {names}. Or call list_areas.",
    )


async def resolve_location(conn: AsyncConnection, location: Location | None) -> Place | None:
    """Return the resolved location, or None when the call gives no location.

    A point wins when the call gives both a point and an area.
    """
    if location is None:
        return None
    if location.lat is not None and location.lon is not None:
        return Place(lat=location.lat, lon=location.lon, radius_m=location.radius_m or DEFAULT_RADIUS_M)
    row = await resolve_area(conn, location.area or "")
    return Place(area_id=row["id"], area_slug=row["slug"], area_name=row["name"])


# Cursor -----------------------------------------------------------------------------------------------


def fingerprint(tool: str, args: dict[str, Any]) -> str:
    """Return a short hash of the tool name and the arguments. A cursor holds it."""
    clean = {k: v for k, v in args.items() if k not in ("cursor", "limit", "include_photos")}
    text = json.dumps([tool, clean], sort_keys=True, default=_json_default, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def encode_cursor(tool: str, fp: str, offset: int) -> str:
    raw = json.dumps({"t": tool, "h": fp, "o": offset}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(tool: str, fp: str, cursor: str | None) -> int:
    """Return the row offset of the cursor. Return 0 when the call gives no cursor."""
    if not cursor:
        return 0
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        data = json.loads(raw)
        offset = int(data["o"])
        same = data["t"] == tool and data["h"] == fp
    except (ValueError, KeyError, TypeError):
        raise ToolInputError(
            "bad_cursor", "The cursor is not valid. Repeat the call with no cursor."
        ) from None
    if not same:
        raise ToolInputError(
            "bad_cursor",
            "The cursor belongs to a different call. "
            "Repeat the call with the same arguments, or with no cursor.",
        )
    if offset < 0 or offset > 100_000:
        raise ToolInputError("bad_cursor", "The cursor is not valid. Repeat the call with no cursor.")
    return offset


# JSON and size -------------------------------------------------------------------------------------


def _json_default(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(exclude_none=True)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "[binary value omitted]"
    return str(value)


def to_json_value(value: Any) -> Any:
    """Return a copy that holds only JSON types."""
    return json.loads(json.dumps(value, default=_json_default, ensure_ascii=False))


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=_json_default)


def size_of(value: Any) -> int:
    return len(dumps(value).encode("utf-8"))


def cut_text(text: str | None, limit: int = LONG_TEXT_CUT) -> str | None:
    """Cut a text to the limit. Add an ellipsis when the text was longer."""
    if text is None or len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


def cut_strings(value: Any, limit: int) -> Any:
    """Return a copy with each string cut to the limit."""
    if isinstance(value, str):
        return cut_text(value, limit)
    if isinstance(value, dict):
        return {k: cut_strings(v, limit) for k, v in value.items()}
    if isinstance(value, list):
        return [cut_strings(v, limit) for v in value]
    return value


@dataclass
class Page:
    """The result of a tool body.

    payload is the JSON object of the result. items_key names the list of rows in it, or is None.
    offset is the row offset of the first row. has_more is True when more rows exist after the last row.
    """

    payload: dict[str, Any]
    items_key: str | None = None
    offset: int = 0
    has_more: bool = False
    fingerprint: str = ""
    max_rows: int = MAX_ROWS
    # A page with no cursor (query_data) sets truncated in place of next_cursor.
    cursorless: bool = False


def fit_page(tool: str, page: Page, max_bytes: int = MAX_RESULT_BYTES) -> tuple[dict[str, Any], int]:
    """Cut the rows of the page to fit max_bytes. Set count and next_cursor. Return the payload and rows."""
    payload = page.payload
    if page.items_key is None:
        if size_of(payload) > max_bytes:
            payload = cut_strings(payload, LONG_TEXT_CUT)
        if size_of(payload) > max_bytes:
            payload = cut_strings(payload, 200)
        return payload, 1
    items = list(payload.get(page.items_key) or [])
    total = len(items)
    keep = min(total, page.max_rows)

    def build(n: int) -> dict[str, Any]:
        more = page.has_more or n < total
        out = dict(payload)
        out[page.items_key] = items[:n]  # type: ignore[index]
        out["count"] = n
        if page.cursorless:
            out["truncated"] = more
        else:
            out["next_cursor"] = encode_cursor(tool, page.fingerprint, page.offset + n) if more else None
        return out

    out = build(keep)
    while keep > 1 and size_of(out) > max_bytes:
        # Remove rows in proportion to the excess, at least one row each step.
        ratio = max_bytes / size_of(out)
        keep = max(1, min(keep - 1, int(keep * ratio)))
        out = build(keep)
    if size_of(out) > max_bytes:
        items[:keep] = cut_strings(items[:keep], LONG_TEXT_CUT)
        out = build(keep)
    if size_of(out) > max_bytes:
        items[:keep] = cut_strings(items[:keep], 200)
        out = build(keep)
    return out, keep


# Audit ----------------------------------------------------------------------------------------------


async def write_call_audit(
    conn: AsyncConnection,
    ctx: RequestContext,
    tool: str,
    status: str,
    *,
    started: float,
    error_code: str | None = None,
    result_bytes: int | None = None,
    result_rows: int | None = None,
) -> int:
    """Write one ops.mcp_call row and return its id. The row holds no free text from the arguments."""
    if not _TOOL_NAME_RE.fullmatch(tool):
        tool = "unknown_tool"
    if error_code is not None and not _TOOL_NAME_RE.fullmatch(error_code):
        error_code = "error"
    cur = await conn.execute(
        """
        INSERT INTO ops.mcp_call (user_id, oauth_client_id, client_kind, endpoint, tool, status, error_code,
                                  duration_ms, result_bytes, result_rows)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (
            ctx.caller.user_id,
            ctx.caller.client_row_id,
            ctx.caller.client_kind,
            "mcp_agent" if ctx.endpoint == "mcp_agent" else "mcp",
            tool,
            status,
            error_code,
            max(0, int((time.monotonic() - started) * 1000)),
            result_bytes,
            result_rows,
        ),
    )
    row = await cur.fetchone()
    return int(row[0]) if row else 0


async def audit_alone(ctx: RequestContext, tool: str, status: str, started: float, error_code: str) -> None:
    """Write one ops.mcp_call row on its own connection. Log a failure and do not raise."""
    try:
        async with ctx.pools.app.connection() as conn:
            await write_call_audit(conn, ctx, tool, status, started=started, error_code=error_code)
    except Exception:  # noqa: BLE001 - The audit must not hide the first error.
        log.exception("The app could not write the ops.mcp_call row of the tool %s.", tool)


# Run a tool -----------------------------------------------------------------------------------------


@dataclass
class Call:
    """What a tool body gets: the request context, an app connection and the call time."""

    ctx: RequestContext
    conn: AsyncConnection
    now: datetime
    tool: str
    args: dict[str, Any]

    @property
    def origin(self) -> str:
        return self.ctx.origin

    @property
    def user_id(self) -> int:
        return self.ctx.caller.user_id

    def fingerprint(self) -> str:
        return fingerprint(self.tool, self.args)

    def offset(self) -> int:
        return decode_cursor(self.tool, self.fingerprint(), self.args.get("cursor"))


Body = Callable[[Call], Awaitable[Page]]

UNEXPECTED_MESSAGE = "The Scout tool failed. Try again later. If the error stays, tell the user."


async def run_tool(tool: str, args: dict[str, Any], body: Body, *, include_photos: bool = False) -> str:
    """Run one read tool body. Return the JSON text of the result. Raise ToolError on a failure."""
    ctx = current()
    started = time.monotonic()
    status, error_code, message = "ok", None, ""
    result_text = ""
    rows = 0
    async with ctx.pools.app.connection() as conn:
        try:
            async with conn.transaction():
                page = await body(Call(ctx, conn, datetime.now(UTC), tool, args))
            page.payload = to_json_value(page.payload)
            page.payload = output_filter.filter_result(
                page.payload, include_photos=include_photos, proxy_origin=ctx.img_proxy.origin
            )
            payload, rows = fit_page(tool, page)
            result_text = dumps(payload)
        except ToolInputError as exc:
            # The message can hold database text. It does not go through filter_result(), so clean it here.
            status, error_code, message = "refused", exc.code, output_filter.clean_error_text(exc.message)
        except output_filter.OutputFilterError:
            log.error("The output filter refused the result of the tool %s.", tool)
            status, error_code, message = "error", "output_filter", UNEXPECTED_MESSAGE
        except Exception:
            log.exception("The tool %s failed.", tool)
            status, error_code, message = "error", "internal", UNEXPECTED_MESSAGE
        await write_call_audit(
            conn,
            ctx,
            tool,
            status,
            started=started,
            error_code=error_code,
            result_bytes=len(result_text.encode("utf-8")) if status == "ok" else None,
            result_rows=rows if status == "ok" else 0,
        )
    if status != "ok":
        raise ToolError(message)
    return result_text


# Server ------------------------------------------------------------------------------------------------


ToolGate = Callable[[RequestContext], Awaitable[frozenset[str]]]

HIDDEN_TOOL_MESSAGE = "This tool is not available for this AI app."
HIDDEN_TOOL_CODE = "tool_hidden"


def called_tools(body: bytes) -> list[tuple[Any, str]]:
    """Return the request id and the tool name of each tools/call request in a JSON-RPC body.

    The body can be one request or a list of requests. A body that is not valid gives an empty list.
    The SDK refuses such a body later.
    """
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return []
    out: list[tuple[Any, str]] = []
    for item in data if isinstance(data, list) else [data]:
        if not isinstance(item, dict) or item.get("method") != "tools/call":
            continue
        params = item.get("params")
        name = params.get("name") if isinstance(params, dict) else None
        if isinstance(name, str):
            request_id = item.get("id")
            out.append((request_id if isinstance(request_id, (str, int)) else None, name))
    return out


# Tools that need one more scope than scout:read: {tool name: scope}. M10 adds the mail tools (mail:read).
# The tool body checks the scope again and writes the audit row of a refused call.
TOOL_SCOPES: dict[str, str] = {}


class ScoutMcpServer(MCPServer):
    """MCPServer that also audits a call that fails before the tool body runs.

    A tool body writes its own ops.mcp_call row. This class writes the row for an unknown tool name and
    for arguments that fail the schema check. Then each call has exactly one row.

    Tool gates (CH-6b): a gate returns the tool names that the caller of the request must not see.
    list_tools() removes these tools. call_tool() refuses them with the status forbidden.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.tool_gates: list[ToolGate] = []

    async def hidden_tools(self, ctx: RequestContext | None) -> frozenset[str]:
        """Return the tool names that the gates hide from the caller. No request context hides nothing."""
        if ctx is None or not self.tool_gates:
            return frozenset()
        hidden: set[str] = set()
        for gate in self.tool_gates:
            hidden |= await gate(ctx)
        return frozenset(hidden)

    async def list_tools(self) -> list[Any]:
        """List the tools of the caller.

        A tool in TOOL_SCOPES shows only when the token holds its scope. A gate can hide more tools.
        """
        ctx = request_var.get()
        held = ctx.caller.scopes if ctx is not None else ()
        hidden = await self.hidden_tools(ctx)
        return [
            t
            for t in await super().list_tools()
            if TOOL_SCOPES.get(t.name) in (None, *held) and t.name not in hidden
        ]

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Any = None) -> Any:
        ctx = request_var.get()
        started = time.monotonic()
        known = self._tool_manager.get_tool(name) is not None
        if not known:
            if ctx is not None:
                await audit_alone(ctx, "unknown_tool", "refused", started, "unknown_tool")
            raise ToolError(f"Unknown tool: {name}")
        if name in await self.hidden_tools(ctx):
            if ctx is not None:
                await audit_alone(ctx, name, "forbidden", started, HIDDEN_TOOL_CODE)
            raise ToolError(HIDDEN_TOOL_MESSAGE)
        try:
            return await super().call_tool(name, arguments, context)
        except ToolError as exc:
            if ctx is not None and isinstance(exc.__cause__, ValidationError):
                await audit_alone(ctx, name, "refused", started, "bad_arguments")
            raise


def add_read_tool(
    server: MCPServer, fn: Callable[..., Any], *, name: str, title: str, description: str
) -> None:
    """Register one read tool with the read annotations and an unstructured JSON text result."""
    server.add_tool(
        fn,
        name=name,
        title=title,
        description=description,
        annotations=read_annotations(title),
        structured_output=False,
    )


# Shared record parts ----------------------------------------------------------------------------------


async def marks_for(
    conn: AsyncConnection, viewer_id: int, pairs: list[tuple[str, int]]
) -> dict[tuple[str, int], list[dict[str, Any]]]:
    """Return the marks of both persons for each record. Only a person with a set mark is in the list."""
    if not pairs:
        return {}
    types = [t for t, _ in pairs]
    ids = [i for _, i in pairs]
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT n.entity_type, n.entity_id, n.author_user_id,
                   coalesce(p.display_name, 'user ' || n.author_user_id) AS person,
                   n.is_favorite, n.rating, n.visited, n.want_to_go, n.dismissed, n.tags, n.via, n.updated_at
              FROM core.note n
              JOIN unnest(%s::text[], %s::bigint[]) AS k(t, i) ON k.t = n.entity_type AND k.i = n.entity_id
              LEFT JOIN core.plan_person p ON p.id = n.author_user_id
             WHERE n.deleted_at IS NULL
               AND (n.is_favorite OR n.rating IS NOT NULL OR n.visited OR n.want_to_go OR n.dismissed
                    OR cardinality(n.tags) > 0)
             ORDER BY n.entity_type, n.entity_id, n.author_user_id
            """,
            (types, ids),
        )
        rows = await cur.fetchall()
    out: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for r in rows:
        out.setdefault((r["entity_type"], int(r["entity_id"])), []).append(mark_view(r, viewer_id))
    return out


def mark_view(row: dict[str, Any], viewer_id: int) -> dict[str, Any]:
    """Shape the marks of one person on one record."""
    out: dict[str, Any] = {"person": row["person"], "is_you": row["author_user_id"] == viewer_id}
    if row["is_favorite"]:
        out["favorite"] = True
    if row["rating"] is not None:
        out["rating"] = row["rating"]
    if row["visited"]:
        out["visited"] = True
    if row["want_to_go"]:
        out["want_to_go"] = True
    if row["dismissed"]:
        out["not_for_us"] = True
    if row["tags"]:
        out["tags"] = list(row["tags"])
    return out


async def direct_plan_notes(
    conn: AsyncConnection, pairs: list[tuple[str, int]], per_record: int = 3
) -> dict[tuple[str, int], dict[str, Any]]:
    """Return the layer 1 note fields of each record from the notes that link to it directly.

    This is the cheap form for a list of rows. get_record uses the full context match of plan_context.
    """
    if not pairs:
        return {}
    types = [t for t, _ in pairs]
    ids = [i for _, i in pairs]
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT k.t AS entity_type, k.i AS entity_id, x.note_ids, x.total
              FROM unnest(%s::text[], %s::bigint[]) AS k(t, i)
              CROSS JOIN LATERAL (
                SELECT (array_agg(n.id ORDER BY n.created_at DESC, n.id DESC))[1:%s] AS note_ids,
                       count(*) AS total
                  FROM core.scouting_note_link sl
                  JOIN core.scouting_note n ON n.id = sl.note_id AND n.status = 'active'
                 WHERE sl.entity_type = k.t AND sl.entity_id = k.i
              ) x
             WHERE x.total > 0
            """,
            (types, ids, per_record),
        )
        rows = await cur.fetchall()
    all_ids = sorted({int(n) for r in rows for n in (r["note_ids"] or [])})
    notes = await pn.load_notes(conn, all_ids)
    out: dict[tuple[str, int], dict[str, Any]] = {}
    for r in rows:
        short = []
        for nid in r["note_ids"] or []:
            note = notes.get(int(nid))
            if note is None:
                continue
            view = pn.note_view(note, [])
            short.append(
                {
                    "note_id": view["note_id"],
                    "summary_line": view["summary_line"],
                    "person": view["person"],
                    "scout_url": None,
                }
            )
        out[(r["entity_type"], int(r["entity_id"]))] = {
            "plan_notes": short,
            "plan_notes_more": max(0, int(r["total"]) - len(short)),
        }
    return out


def add_plan_notes(
    row: dict[str, Any], key: tuple[str, int], notes: dict[tuple[str, int], dict[str, Any]], origin: str
) -> None:
    """Set plan_notes and plan_notes_more on one result row, with a scout_url for each note."""
    found = notes.get(key)
    items = []
    if found:
        for n in found["plan_notes"]:
            items.append({**n, "scout_url": links.note_url(n["note_id"], origin)})
    row["plan_notes"] = items
    row["plan_notes_more"] = found["plan_notes_more"] if found else 0


async def photo_block(call: Call, listing_id: int) -> dict[str, Any]:
    """Return the photo part of one listing for a result with include_photos.

    6 or fewer photos, each with a signed proxy URL and the scout_url of the listing gallery.
    A listing that fails listings.detail_filter gets no photo URL (L10 rule).
    """
    config = call.ctx.img_proxy
    gallery = links.listing_gallery_url(listing_id, call.origin)
    answer = await output_filter.listing_photo_links(call.conn, listing_id, config, call.now)
    if answer is None:
        return {"photos": [], "photos_note": "The listing does not exist.", "gallery_url": gallery}
    items = [
        {"seq": p["seq"], "url": p["medium"], "scout_url": gallery}
        for p in answer["photos"][: output_filter.MAX_PHOTOS]
    ]
    block: dict[str, Any] = {"photos": items, "gallery_url": gallery}
    if not answer["filter"]["passes"]:
        block["photos_note"] = "Photos outside your filter. Open the gallery link in Scout."
    elif not config.ready:
        block["photos_note"] = "The photo proxy is off. Open the gallery link in Scout."
    elif items:
        block["photos_expire_at"] = answer["expires_at"]
        block["photos_note"] = "Each photo link works for 7 days. The gallery link always works."
    else:
        block["photos_note"] = "Scout has no photo of this listing."
    return block


__all__ = [
    "Call",
    "CursorArg",
    "LimitArg",
    "Location",
    "LocationArg",
    "Page",
    "PhotosArg",
    "Place",
    "RequestContext",
    "ScoutMcpServer",
    "ToolGate",
    "ToolInputError",
    "add_read_tool",
    "called_tools",
    "current",
    "fit_page",
    "read_annotations",
    "request_var",
    "resolve_location",
    "run_tool",
    "write_call_audit",
]
