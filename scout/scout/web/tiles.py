"""Basemap fallback file route (PLAN.md section 9.1, work package P0-07).

The app serves the Protomaps PMTiles file from the tiles folder (owner action 0.16). The map reads the
file with HTTP Range requests through the pmtiles protocol. Starlette FileResponse answers Range requests.

Rules:
- Each request needs a full session. The file is large, so the route is not open to the internet.
- The name must match NAME_PATTERN. The route never serves a path outside the tiles folder.
- A missing file gives 404. The web app then uses no basemap and shows a message.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi import Path as PathParam
from fastapi.responses import FileResponse

from scout.auth.deps import require_user

# compose.yml mounts /mnt/user/appdata/scout/tiles read-only at /srv/tiles in the app container.
TILES_DIR_ENV = "SCOUT_TILES_DIR"
DEFAULT_TILES_DIR = "/srv/tiles"
NAME_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,62}\.pmtiles$"
MEDIA_TYPE = "application/vnd.pmtiles"

router = APIRouter(prefix="/tiles", tags=["tiles"], dependencies=[Depends(require_user)])


def tiles_dir() -> Path:
    """Return the tiles folder from the environment."""
    return Path(os.environ.get(TILES_DIR_ENV) or DEFAULT_TILES_DIR)


@router.api_route("/{name}", methods=["GET", "HEAD"], include_in_schema=False)
async def tile_file(name: Annotated[str, PathParam(pattern=NAME_PATTERN)]) -> FileResponse:
    """Return the PMTiles file. A Range request gets 206 with the requested bytes."""
    base = tiles_dir().resolve()
    path = (base / name).resolve()
    if path.parent != base or not path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The basemap file does not exist.")
    # The file changes only when the owner replaces it. The browser checks the ETag after one hour.
    return FileResponse(path, media_type=MEDIA_TYPE, headers={"Cache-Control": "private, max-age=3600"})
