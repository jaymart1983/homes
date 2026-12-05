"""Metadata check of the layer catalog (subsystem-area-intel.md section 5 and row AI-2).

A layer of core.gis_layer becomes active (or stale) only after this check. The check sends one
metadata request for each layer (GET <layer url>?f=json) through scout.egress. It confirms these facts:
1. The server returned the layer metadata with no "error" object.
2. The layer id of the metadata is the id at the end of the URL.
3. The geometry type is the type of the catalog row.
4. The layer has each field of out_fields, of field_map and the group_field (exact names).
5. For a layer with out_fields "*": each personal field of the layer matches a strip_fields pattern.

Result of a check:
- passed: fields_checked_at = now(). A layer with no confirmed check gets state = planned_state.
  A layer with a confirmed check keeps its state. Thus --recheck keeps a state that an admin set.
- failed (a fact above is false): fields_checked_at = NULL, state = off. The note names the reason.
- not checked (switch off, block, network error, HTTP 5xx): no state change. The note names the reason.

The check creates one jobs.run row (kind "enrich"). Each request goes through the request gate
(provider switches, block rule), the budget and the egress client (allowlist, path prefixes, gap, ledger).
Layers of different providers run at the same time. Layers of one provider run one after the other.

Usage in the worker container. Enable the providers first (scout/ops/runbooks/gis-layers.md):
    python -m scout.records.gis_layer_check              Check each layer with no confirmed field list.
    python -m scout.records.gis_layer_check --recheck    Check each layer again.
    python -m scout.records.gis_layer_check --key slc_parcels --key udot_projects
    python -m scout.records.gis_layer_check --list       Show the layers that need a check. Send no request.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from typing import Any

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from scout.egress.allowlist import EgressDenied
from scout.ingest.gate import EgressClient, GatedHttp
from scout.ingest.provider_state import (
    GlobalPauseOn,
    ProviderBlocked,
    ProviderDisabled,
    ProviderPaused,
    SendRefused,
)
from scout.records.gis_layers_seed import PERSONAL_FIELD_RE, field_map_sources

log = logging.getLogger(__name__)

ACTOR = "job:gis_layer_check"
MAX_NOTE = 2000
MAX_LIST = 12
GEOMETRY_TYPES = {
    "esriGeometryPoint": "point",
    "esriGeometryMultipoint": "point",
    "esriGeometryPolyline": "line",
    "esriGeometryPolygon": "polygon",
}
LAYER_ID_RE = re.compile(r"/([0-9]{1,4})$")
PASSED, FAILED, NOT_CHECKED = "passed", "failed", "not_checked"
# These refusals stop each other request of the same provider in this check.
PROVIDER_STOPS = (GlobalPauseOn, ProviderDisabled, ProviderPaused, ProviderBlocked)


@dataclass(frozen=True)
class LayerSpec:
    """The catalog values of one layer that the check reads."""

    key: str
    provider_key: str
    url: str
    geometry_type: str | None
    out_fields: tuple[str, ...]
    strip_fields: tuple[str, ...]
    field_map: Mapping[str, Any]
    group_field: str | None
    planned_state: str

    def needed_fields(self) -> list[str]:
        """Return each field that the layer must have, in order, with no repeat."""
        names: dict[str, None] = {}
        for name in self.out_fields:
            if name != "*":
                names.setdefault(name, None)
        for name in field_map_sources(self.field_map):
            names.setdefault(name, None)
        if self.group_field:
            names.setdefault(self.group_field, None)
        return list(names)


@dataclass(frozen=True)
class Outcome:
    """Result of the check of one layer."""

    key: str
    result: str
    note: str


@dataclass
class CheckReport:
    """Result of one check run."""

    run_id: int | None
    outcomes: list[Outcome] = field(default_factory=list)

    @property
    def passed(self) -> list[str]:
        return [o.key for o in self.outcomes if o.result == PASSED]

    @property
    def failed(self) -> list[str]:
        return [o.key for o in self.outcomes if o.result == FAILED]

    @property
    def not_checked(self) -> list[str]:
        return [o.key for o in self.outcomes if o.result == NOT_CHECKED]


def _short(names: Sequence[str]) -> str:
    text = ", ".join(names[:MAX_LIST])
    return text + (f" and {len(names) - MAX_LIST} more" if len(names) > MAX_LIST else "")


def _clip(text: str) -> str:
    return text if len(text) <= MAX_NOTE else text[: MAX_NOTE - 3] + "..."


# Pure comparison ------------------------------------------------------------------------------------------


def compare_metadata(spec: LayerSpec, metadata: Any) -> Outcome:
    """Compare one layer with its metadata document. This function sends no request.

    The metadata is untrusted data from the server. The function reads only the keys id,
    geometryType, fields and error. The note holds field names and short values, never a URL.
    """
    if not isinstance(metadata, Mapping):
        return Outcome(spec.key, FAILED, "The metadata is not a JSON object.")
    error = metadata.get("error")
    if error is not None:
        code = error.get("code") if isinstance(error, Mapping) else None
        message = str(error.get("message", ""))[:200] if isinstance(error, Mapping) else ""
        result = NOT_CHECKED if isinstance(code, int) and code >= 500 else FAILED
        return Outcome(spec.key, result, f"The server returned the error {code}: {message}".strip())
    raw_fields = metadata.get("fields")
    if not isinstance(raw_fields, list) or not raw_fields:
        return Outcome(spec.key, FAILED, "The metadata has no field list. The URL is probably not a layer.")
    names = [str(f.get("name")) for f in raw_fields if isinstance(f, Mapping) and f.get("name")]

    problems: list[str] = []
    expected_id = LAYER_ID_RE.search(spec.url)
    layer_id = metadata.get("id")
    if expected_id is None:
        problems.append("The URL does not end with a layer id.")
    elif layer_id is not None and str(layer_id) != expected_id.group(1):
        problems.append(f"The metadata has the layer id {layer_id}, not {expected_id.group(1)}.")
    geometry = GEOMETRY_TYPES.get(str(metadata.get("geometryType")))
    if spec.geometry_type is not None and geometry != spec.geometry_type:
        problems.append(f"The geometry type is {geometry or 'none'}, not {spec.geometry_type}.")

    present = set(names)
    missing = [n for n in spec.needed_fields() if n not in present]
    if missing:
        lower = {n.lower(): n for n in names}
        hints = [f"{m} (the layer has {lower[m.lower()]})" for m in missing if m.lower() in lower]
        problems.append(
            f"The layer does not have the fields {_short(missing)}."
            + (f" Case differences: {_short(hints)}." if hints else "")
        )
    if "*" in spec.out_fields:
        personal = [n for n in names if PERSONAL_FIELD_RE.search(n)]
        uncovered = [n for n in personal if not any(fnmatchcase(n, p) for p in spec.strip_fields)]
        if uncovered:
            problems.append(
                f"These personal fields do not match a strip_fields pattern: {_short(uncovered)}."
            )

    if problems:
        return Outcome(spec.key, FAILED, _clip(" ".join(problems)))
    count = len(spec.needed_fields())
    wildcard = (
        " The wildcard layer has no personal field outside strip_fields." if "*" in spec.out_fields else ""
    )
    return Outcome(spec.key, PASSED, f"Confirmed {count} fields and the geometry type.{wildcard}")


# Database -------------------------------------------------------------------------------------------------

# A statewide_cache layer (AI-7) is a 511 API with no ArcGIS metadata. The check skips it.
_SELECT_SQL = """
SELECT key, provider_key, url, geometry_type, out_fields, strip_fields, field_map, group_field, planned_state
  FROM core.gis_layer
 WHERE (%(recheck)s OR fields_checked_at IS NULL)
   AND query_mode <> 'statewide_cache'
   AND (%(keys)s::text[] IS NULL OR key = ANY (%(keys)s::text[]))
 ORDER BY provider_key, key
"""

# A passed check confirms the values that the check read. A change in the meantime keeps the row as it is.
# Only a layer with no confirmed check gets its planned state. A later check keeps a state that an admin set.
_CONFIRM_SQL = """
UPDATE core.gis_layer
   SET fields_checked_at = now(), fields_check_note = %(note)s,
       state = CASE WHEN fields_checked_at IS NULL THEN planned_state ELSE state END
 WHERE key = %(key)s AND url = %(url)s AND out_fields = %(out_fields)s AND strip_fields = %(strip_fields)s
   AND field_map = %(field_map)s::jsonb AND group_field IS NOT DISTINCT FROM %(group_field)s
"""
_FAIL_SQL = """
UPDATE core.gis_layer
   SET fields_checked_at = NULL, state = 'off', fields_check_note = %(note)s
 WHERE key = %(key)s
"""
_NOTE_SQL = "UPDATE core.gis_layer SET fields_check_note = %(note)s WHERE key = %(key)s"


async def load_specs(
    pool: AsyncConnectionPool, *, keys: Sequence[str] | None = None, recheck: bool = False
) -> list[LayerSpec]:
    """Return the layers that need a check."""
    async with pool.connection() as conn:
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(_SELECT_SQL, {"recheck": recheck, "keys": list(keys) if keys else None})
        rows = await cur.fetchall()
    return [
        LayerSpec(
            key=r["key"],
            provider_key=r["provider_key"],
            url=r["url"],
            geometry_type=r["geometry_type"],
            out_fields=tuple(r["out_fields"]),
            strip_fields=tuple(r["strip_fields"]),
            field_map=r["field_map"],
            group_field=r["group_field"],
            planned_state=r["planned_state"],
        )
        for r in rows
    ]


async def _store(pool: AsyncConnectionPool, spec: LayerSpec, outcome: Outcome) -> Outcome:
    params = {
        "key": spec.key,
        "note": outcome.note,
        "url": spec.url,
        "out_fields": list(spec.out_fields),
        "strip_fields": list(spec.strip_fields),
        "field_map": json.dumps(spec.field_map),
        "group_field": spec.group_field,
    }
    async with pool.connection() as conn:
        if outcome.result == PASSED:
            cur = await conn.execute(_CONFIRM_SQL, params)
            if cur.rowcount == 0:
                outcome = Outcome(
                    spec.key, NOT_CHECKED, "The layer changed during the check. Run the check again."
                )
                await conn.execute(_NOTE_SQL, {"key": spec.key, "note": outcome.note})
        elif outcome.result == FAILED:
            await conn.execute(_FAIL_SQL, params)
        else:
            await conn.execute(_NOTE_SQL, params)
    return outcome


def _body(response: Any) -> bytes:
    content = getattr(response, "content", None)
    if isinstance(content, bytes):
        return content
    raw = getattr(response, "raw", None)
    return raw if isinstance(raw, bytes) else b""


async def _check_one(gate: GatedHttp, spec: LayerSpec) -> Outcome:
    """Send the metadata request of one layer and compare the result. Raise a provider stop."""
    try:
        response = await gate.request("GET", spec.url, params={"f": "json"})
    except PROVIDER_STOPS:
        raise
    except EgressDenied:
        return Outcome(spec.key, FAILED, "The egress allowlist refused the URL. Check the provider row.")
    except SendRefused as exc:
        return Outcome(spec.key, NOT_CHECKED, f"The request did not leave: {type(exc).__name__}.")
    except Exception as exc:  # noqa: BLE001 - a network error of one layer must not stop the other layers.
        return Outcome(spec.key, NOT_CHECKED, f"The request failed: {type(exc).__name__}.")
    status = response.status_code
    if status >= 500:
        return Outcome(spec.key, NOT_CHECKED, f"The server returned HTTP {status}. Try again later.")
    if status != 200:
        return Outcome(spec.key, FAILED, f"The server returned HTTP {status}.")
    try:
        metadata = json.loads(_body(response))
    except ValueError:
        return Outcome(spec.key, FAILED, "The response is not JSON.")
    return compare_metadata(spec, metadata)


async def _check_provider(
    pool: AsyncConnectionPool, client: EgressClient, run_id: int, provider_key: str, specs: list[LayerSpec]
) -> list[Outcome]:
    gate = GatedHttp(pool, provider_key=provider_key, run_id=run_id, client=client)
    outcomes: list[Outcome] = []
    stop: str | None = None
    for spec in specs:
        if stop is None:
            try:
                outcome = await _check_one(gate, spec)
            except PROVIDER_STOPS as exc:
                stop = f"Not checked. The provider {provider_key} refused the request: {type(exc).__name__}."
                outcome = Outcome(spec.key, NOT_CHECKED, stop)
        else:
            outcome = Outcome(spec.key, NOT_CHECKED, stop)
        outcomes.append(await _store(pool, spec, outcome))
    return outcomes


async def check_layers(
    pool: AsyncConnectionPool,
    client: EgressClient,
    *,
    keys: Sequence[str] | None = None,
    recheck: bool = False,
    actor: str = ACTOR,
) -> CheckReport:
    """Check each selected layer with one metadata request. Return the report.

    client is the egress client stack (BudgetedClient around EgressHttpClient in the worker).
    The function sends no request when no layer needs a check.
    """
    specs = await load_specs(pool, keys=keys, recheck=recheck)
    if not specs:
        return CheckReport(run_id=None)
    async with pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO jobs.run (kind, requested_by) VALUES ('enrich', %s) RETURNING id", (actor,)
        )
        row = await cur.fetchone()
    assert row is not None
    run_id = int(row[0])
    by_provider: dict[str, list[LayerSpec]] = {}
    for spec in specs:
        by_provider.setdefault(spec.provider_key, []).append(spec)
    report = CheckReport(run_id=run_id)
    outcome_text: str | None = None
    try:
        results = await asyncio.gather(
            *(_check_provider(pool, client, run_id, key, group) for key, group in by_provider.items())
        )
        for group_outcomes in results:
            report.outcomes.extend(group_outcomes)
    except BaseException as exc:
        outcome_text = f"The check stopped: {type(exc).__name__}."
        raise
    finally:
        run_outcome = "error" if outcome_text or report.not_checked else "ok"
        passed, failed, skipped = len(report.passed), len(report.failed), len(report.not_checked)
        summary = outcome_text or f"{passed} passed, {failed} failed, {skipped} not checked."
        async with pool.connection() as conn:
            await conn.execute(
                "UPDATE jobs.run SET finished_at = now(), outcome = %s, error = %s, records_seen = %s,"
                " rows_updated = %s WHERE id = %s",
                (
                    run_outcome,
                    summary if run_outcome == "error" else None,
                    len(report.outcomes),
                    len(report.passed),
                    run_id,
                ),
            )
    log.info(
        "The layer metadata check ended: %s passed, %s failed, %s not checked.",
        len(report.passed),
        len(report.failed),
        len(report.not_checked),
    )
    return report


# Command line ---------------------------------------------------------------------------------------------


async def _amain(args: argparse.Namespace) -> int:
    # The worker modules load only here, so the pure functions above need no worker settings.
    from scout.egress.budget import BudgetedClient
    from scout.egress.http import worker_egress
    from scout.jobs.config import load_worker_settings

    settings = load_worker_settings()
    pool = AsyncConnectionPool(
        settings.conninfo("scout-gis-layer-check"),
        kwargs={"autocommit": True},
        min_size=1,
        max_size=8,
        open=False,
    )
    await pool.open(wait=True, timeout=60)
    try:
        if args.list:
            specs = await load_specs(pool, keys=args.key, recheck=args.recheck)
            for spec in specs:
                print(f"{spec.key}\t{spec.provider_key}")
            print(f"{len(specs)} layers need a check. No request was sent.")
            return 0
        egress = worker_egress(pool)
        try:
            report = await check_layers(
                pool, BudgetedClient(pool, egress), keys=args.key, recheck=args.recheck
            )
        finally:
            await egress.aclose()
    finally:
        await pool.close()
    for outcome in report.outcomes:
        print(f"{outcome.key}\t{outcome.result}\t{outcome.note}")
    print(
        f"Run {report.run_id}: {len(report.passed)} passed, {len(report.failed)} failed, "
        f"{len(report.not_checked)} not checked."
    )
    return 0 if not report.failed and not report.not_checked else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check the fields of each GIS layer with one metadata request."
    )
    parser.add_argument("--key", action="append", help="Check only this layer. Repeat for more layers.")
    parser.add_argument("--recheck", action="store_true", help="Check layers that passed before, too.")
    parser.add_argument(
        "--list", action="store_true", help="Show the layers that need a check. Send no request."
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    return asyncio.run(_amain(args))


if __name__ == "__main__":
    sys.exit(main())
