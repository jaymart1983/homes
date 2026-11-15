"""Explorer API (read path of proposal-data-first.md section 9.4).

The explorer uses the role scout_explorer. The SQL console uses the role scout_readonly.
Neither role has a right on the schema auth. The schema auth is never in the catalog.

Each response goes through the explorer form of the output filter (E-8 and E-9, subsystem-listings.md P8).
The explorer shows the stored text of each table, also url_medium, url_large and raw payloads.
A portal image URL never leaves the server as a URL. The filter writes "hxxp" for "http" and "[.]" for
the last dot of the host. A portal page URL stays as it is. The web app shows each value as plain text.
"""

from __future__ import annotations

from typing import Annotated

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field

from scout.api.output_filter import defang
from scout.auth.deps import check_change, get_pools, require_user
from scout.explorer import console, rows
from scout.explorer.catalog import VISIBLE_SCHEMAS, load_catalog

router = APIRouter(
    prefix="/api/explorer", tags=["explorer"], dependencies=[Depends(require_user), Depends(check_change)]
)

_NAME = r"^[a-z_][a-z0-9_]{0,62}$"


class SqlBody(BaseModel):
    sql: str = Field(min_length=1, max_length=console.MAX_SQL_LENGTH)
    limit: int = Field(default=console.DEFAULT_LIMIT, ge=1, le=console.MAX_LIMIT)


def _not_found() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, "The table does not exist or is not visible.")


@router.get("/catalog")
async def catalog(request: Request) -> dict:
    """List the visible tables of the schemas core, raw, jobs, ops and ref."""
    async with get_pools(request).explorer.connection() as conn:
        tables = await load_catalog(conn)
    return defang(
        {"schemas": list(VISIBLE_SCHEMAS), "tables": [t.as_dict(with_columns=False) for t in tables]}
    )


@router.get("/tables/{schema}/{table}")
async def table_info(
    request: Request,
    schema: Annotated[str, Path(pattern=_NAME)],
    table: Annotated[str, Path(pattern=_NAME)],
) -> dict:
    """Return the columns, keys, foreign keys and comments of one table."""
    async with get_pools(request).explorer.connection() as conn:
        found = await load_catalog(conn, schema, table)
    if not found:
        raise _not_found()
    return defang(found[0].as_dict())


@router.get("/tables/{schema}/{table}/rows")
async def table_rows(
    request: Request,
    schema: Annotated[str, Path(pattern=_NAME)],
    table: Annotated[str, Path(pattern=_NAME)],
    sort: Annotated[str | None, Query(max_length=63)] = None,
    desc: bool = False,
    f: Annotated[list[str] | None, Query(max_length=20)] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    cursor: Annotated[str | None, Query(max_length=4000)] = None,
    limit: Annotated[int, Query(ge=1, le=rows.MAX_LIMIT)] = rows.DEFAULT_LIMIT,
) -> dict:
    """Return one page of rows. Use next_cursor for the next page (keyset paging)."""
    try:
        filters = [rows.parse_filter(x) for x in f or []]
    except rows.ExplorerInputError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    async with get_pools(request).explorer.connection() as conn:
        found = await load_catalog(conn, schema, table)
        if not found:
            raise _not_found()
        try:
            page = await rows.fetch_rows(
                conn, found[0], sort=sort, descending=desc, filters=filters, q=q, cursor=cursor, limit=limit
            )
        except rows.ExplorerInputError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
        except psycopg.errors.QueryCanceled:
            raise HTTPException(status.HTTP_504_GATEWAY_TIMEOUT, "The query took too long.") from None
        except (psycopg.errors.DataError, psycopg.errors.SyntaxErrorOrAccessRuleViolation):
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, "A filter or cursor value is not valid."
            ) from None
    return defang(jsonable_encoder(page))


@router.post("/sql")
async def run_sql(body: SqlBody, request: Request) -> dict:
    """Run one read-only query with the role scout_readonly. Time limit 5 seconds, row limit on the server."""
    async with get_pools(request).readonly.connection() as conn:
        try:
            result = await console.run_query(conn, body.sql, body.limit)
        except psycopg.errors.QueryCanceled:
            raise HTTPException(
                status.HTTP_504_GATEWAY_TIMEOUT, "The query took more than 5 seconds."
            ) from None
        except psycopg.errors.InsufficientPrivilege:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN, "The SQL console cannot read this table or column."
            ) from None
        except psycopg.Error as exc:
            diag = exc.diag.message_primary or "The query failed."
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"The query failed: {diag}") from None
    return defang(jsonable_encoder(result))
