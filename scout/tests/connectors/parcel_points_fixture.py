"""Test data builders for the parcel point import (work package AI-9).

The builders write small dBASE tables, point shapefiles and ZIP archives in memory.
MockLayer answers the keyset page queries of the import as an ArcGIS layer does.
No function of this module sends a request.
"""

from __future__ import annotations

import io
import json
import re
import struct
import zipfile
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

import httpx

FIXTURES = Path(__file__).parent / "fixtures" / "parcel_points"

# The .prj text of the Ada County points file (read on 2026-11-15).
ADA_PRJ = (
    'PROJCS["NAD_1983_Idaho-Ada_County",GEOGCS["GCS_North_American_1983",'
    'DATUM["D_North_American_1983",SPHEROID["GRS_1980",6378137.0,298.257222101]],'
    'PRIMEM["Greenwich",0.0],UNIT["Degree",0.0174532925199433]],PROJECTION["Transverse_Mercator"],'
    'PARAMETER["False_Easting",2625138.996430666],PARAMETER["False_Northing",0.0],'
    'PARAMETER["Central_Meridian",-115.75],PARAMETER["Scale_Factor",1.00011328],'
    'PARAMETER["Latitude_Of_Origin",41.66666666666666],UNIT["Foot_US",0.3048006096012192]]'
)
# The same projection as a PROJ text. PROJ wants the false easting in meters.
ADA_PROJ4 = (
    "+proj=tmerc +lat_0=41.66666666666666 +lon_0=-115.75 +k=1.00011328 "
    f"+x_0={2625138.996430666 * 0.3048006096012192!r} +y_0=0 +ellps=GRS80 +units=us-ft +no_defs"
)


def load_features(name: str) -> list[dict[str, Any]]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))["features"]


def build_dbf(
    fields: Sequence[tuple[str, int]],
    rows: Sequence[Sequence[str]],
    *,
    updated: date = date(2026, 11, 11),
    deleted: Sequence[int] = (),
) -> bytes:
    """Return a dBASE III table with character fields. deleted lists the row numbers with the delete flag."""
    record_len = 1 + sum(size for _, size in fields)
    header_len = 32 + 32 * len(fields) + 1
    out = io.BytesIO()
    out.write(
        struct.pack(
            "<BBBBIHH", 3, updated.year - 1900, updated.month, updated.day, len(rows), header_len, record_len
        )
    )
    out.write(b"\0" * 20)
    for name, size in fields:
        out.write(name.encode("ascii").ljust(11, b"\0") + b"C" + b"\0" * 4 + bytes([size, 0]) + b"\0" * 14)
    out.write(b"\x0d")
    for number, row in enumerate(rows):
        out.write(b"*" if number in deleted else b" ")
        for (_, size), value in zip(fields, row, strict=True):
            out.write(value.encode("latin-1")[:size].ljust(size))
    out.write(b"\x1a")
    return out.getvalue()


def build_point_shp(points: Sequence[tuple[float, float] | None], *, shape_type: int = 11) -> bytes:
    """Return a point shapefile. Type 11 is PointZ, as in the Ada County file. None gives a null shape."""
    body = io.BytesIO()
    for number, point in enumerate(points, start=1):
        if point is None:
            content = struct.pack("<i", 0)
        elif shape_type == 11:
            content = struct.pack("<i4d", 11, point[0], point[1], 0.0, 0.0)
        else:
            content = struct.pack("<i2d", shape_type, point[0], point[1])
        body.write(struct.pack(">ii", number, len(content) // 2) + content)
    data = body.getvalue()
    header = struct.pack(">i", 9994) + b"\0" * 20 + struct.pack(">i", (100 + len(data)) // 2)
    header += struct.pack("<ii", 1000, shape_type) + struct.pack("<8d", *([0.0] * 8))
    return header + data


def build_zip(files: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return out.getvalue()


POINT_FIELDS = (("PARCEL", 50), ("PROPYEAR", 5), ("PROPCODE", 1), ("ADDRESS", 60), ("ZONING", 30))
RESI_FIELDS = (("PARCEL", 11), ("OCCDATE", 10), ("NOOFDWELLI", 1), ("YEARBUILT", 4))


def ada_points_zip(
    rows: Sequence[tuple[str, str, tuple[float, float] | None]], *, prj: str = ADA_PRJ
) -> bytes:
    """Return a points archive. Each row is (parcel, propcode, (x, y) in county feet)."""
    table = build_dbf(
        POINT_FIELDS, [(parcel, "2026", code, f"100 SECRET ST {parcel}", "R-1") for parcel, code, _ in rows]
    )
    return build_zip(
        {
            "parcelpointspublic.cpg": b"UTF-8",
            "parcelpointspublic.dbf": table,
            "parcelpointspublic.prj": prj.encode(),
            "parcelpointspublic.shp": build_point_shp([point for _, _, point in rows]),
            "parcelpointspublic.shp.xml": b"<metadata/>",
        }
    )


def ada_chars_zip(rows: Sequence[tuple[str, str]], *, updated: date = date(2026, 11, 11)) -> bytes:
    """Return a characteristics archive. Each row is (parcel, NOOFDWELLI) of resichar.dbf."""
    table = build_dbf(
        RESI_FIELDS, [(parcel, "", dwellings, "1999") for parcel, dwellings in rows], updated=updated
    )
    other = build_dbf((("PARCEL", 11),), [("X",)])
    return build_zip({"resichar.dbf": table, "commchar.dbf": other, "landchar.dbf": other})


_CURSOR_RE = re.compile(r"OBJECTID > (\d+)")


class MockLayer:
    """A mock ArcGIS layer for keyset pages. It returns page_size features or fewer for each request.

    status holds the HTTP status of the next requests. An empty list means 200.
    The layer also answers the row count request (returnCountOnly). count_requests holds these requests.
    count replaces the row count of the answer. count_status replaces its HTTP status.
    cut_after makes the pages end early: the pages give only the first cut_after features and then
    report no more rows. The row count stays the count of all features.
    """

    def __init__(
        self, host: str, path: str, features: list[dict[str, Any]], *, page_size: int = 2000
    ) -> None:
        self.host = host
        self.path = path
        self.features = sorted(features, key=lambda f: f["attributes"]["OBJECTID"])
        self.page_size = page_size
        self.status: list[int] = []
        self.requests: list[httpx.Request] = []
        self.count_requests: list[httpx.Request] = []
        self.count: int | None = None
        self.count_status = 200
        self.cut_after: int | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.host == self.host and request.url.path == self.path
        if request.url.params.get("returnCountOnly") == "true":
            self.count_requests.append(request)
            assert "OBJECTID" not in request.url.params["where"] and request.url.params["f"] == "json"
            if self.count_status != 200:
                return httpx.Response(self.count_status, text="error")
            count = len(self.features) if self.count is None else self.count
            return httpx.Response(200, content=json.dumps({"count": count}).encode())
        self.requests.append(request)
        if self.status:
            code = self.status.pop(0)
            if code != 200:
                return httpx.Response(code, text="error")
        params = request.url.params
        match = _CURSOR_RE.search(params["where"])
        assert match and params["orderByFields"] == "OBJECTID" and params["f"] == "json"
        cursor = int(match.group(1))
        served = self.features if self.cut_after is None else self.features[: self.cut_after]
        rest = [f for f in served if f["attributes"]["OBJECTID"] > cursor]
        limit = min(self.page_size, int(params["resultRecordCount"]))
        body: dict[str, Any] = {"features": rest[:limit]}
        if len(rest) > limit:
            body["exceededTransferLimit"] = True
        return httpx.Response(
            200, content=json.dumps(body).encode(), headers={"content-type": "application/json"}
        )
