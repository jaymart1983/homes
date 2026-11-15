"""Agent screen tools submit_screen_results and submit_verified_findings (work package AG-4b).

Sources: subsystem-ai-agents.md sections 4.4, 6.4, 6.5 and 6.9, PLAN.md section 13.7 row AG-4b.

The model gives verdicts only. The server applies the code rule of section 6.4 and gives the result.
The AI never rejects a listing.

submit_screen_results:
1. Each item one time, 40 items or fewer for each call. Each item, listing and criterion must be part of
   the claim (not_in_claim). A criterion of another claimed search gives validation_failed.
2. Each item needs exactly one finding for each criterion of its claimed search.
3. Each photo_key must exist in the current photo set of the listing.
4. Rules 1 to 5 give the result of each item. Rule 6 (the verify cap) keeps the top listings of the
   run in the verify list. The cap is the plan setting (8 on Ultra, 6 on Max). A "match" listing above
   the cap becomes a "Screen only" candidate. For a search with no must criterion it gets "low_score".
5. Without photos (setting agents.photo_path = P-C, or photos_seen = 0), each "no" counts as "unclear".

submit_verified_findings:
1. Only listings that submit_screen_results put in the verify list of this run. 10 or fewer for each call.
2. Rules 1 to 5 apply again to the verify findings. A weak or low_score result adds no candidate row.
   Each other result writes a candidate with verified = true.

Candidate rule (section 6.5): a decided candidate keeps its state and flags. The tools never delete a row.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from scout.core import agent_rules as rules
from scout.core.agent_rules import AgentError, Finding
from scout.jobs.agents_fire import read_caps
from scout.mcp.agent_server import AgentContext
from scout.mcp.tools.agent_common import (
    AuditRow,
    Claim,
    ToolOutput,
    current_photo_keys,
    insert_findings,
    load_claim,
    read_photo_path,
    run_tool,
    unknown_photo_keys,
    write_candidate,
)


def _check_run(claim: Claim, run_id: object) -> None:
    if not isinstance(run_id, int) or isinstance(run_id, bool) or run_id != claim.run_id:
        raise AgentError(
            "not_in_claim", "The run_id is not the run of the claim.", details=[f"run_id {run_id}"]
        )


def _verdicts(findings: Sequence[Finding]) -> dict[int, rules.Verdict]:
    return {f.criterion_id: rules.Verdict(f.criterion_id, f.verdict, f.confidence) for f in findings}


def _check_findings(
    claim: Claim,
    findings: Sequence[Finding],
    search_ids: Sequence[int],
    path: str,
    outside: list[str],
    errors: list[str],
) -> dict[int, list[Finding]]:
    """Split the findings by search. Collect the criteria outside the claim and the coverage errors.

    Each criterion of each named search needs exactly one finding.
    """
    by_criterion = claim.criterion_search
    split: dict[int, list[Finding]] = {sid: [] for sid in search_ids}
    seen: set[int] = set()
    for n, f in enumerate(findings):
        sid = by_criterion.get(f.criterion_id)
        if sid is None:
            outside.append(f"{path}.findings.{n}: criterion {f.criterion_id}")
            continue
        if sid not in split:
            errors.append(f"{path}.findings.{n}: criterion {f.criterion_id} belongs to another search.")
            continue
        if f.criterion_id in seen:
            errors.append(f"{path}.findings.{n}: criterion {f.criterion_id} has two findings.")
            continue
        seen.add(f.criterion_id)
        split[sid].append(f)
    for sid in search_ids:
        missing = sorted(claim.searches[sid].criterion_ids - seen)
        if missing:
            errors.append(f"{path}: no finding for the criteria {missing} of search {sid}.")
    return split


async def _items(conn: AsyncConnection, run_id: int) -> dict[int, dict[str, Any]]:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT s.id, s.listing_id, s.saved_search_id, s.photo_set, s.state, s.verify, s.result,
                   s.code_signals, l.list_date
              FROM core.screen_item s
              JOIN core.listing l ON l.id = s.listing_id
             WHERE s.run_id = %s
             ORDER BY s.id
               FOR UPDATE OF s
            """,
            (run_id,),
        )
        return {int(r["id"]): r for r in await cur.fetchall()}


async def _verify_photo_keys(
    conn: AsyncConnection, run_id: int, listing_id: int, items: Sequence[Mapping[str, Any]], keys: set[str]
) -> list[str]:
    """Return up to 10 photo keys for the verifier: the screen evidence first, then the tagged photos."""
    cur = await conn.execute(
        """
        SELECT evidence FROM core.photo_finding
         WHERE run_id = %s AND listing_id = %s AND stage = 'screen'
         ORDER BY id
        """,
        (run_id, listing_id),
    )
    ordered: list[str] = []
    for (evidence,) in await cur.fetchall():
        for e in evidence or ():
            if isinstance(e, Mapping) and isinstance(e.get("photo_key"), str):
                ordered.append(e["photo_key"])
    for item in items:
        signals = item.get("code_signals") or {}
        for crit in signals.values() if isinstance(signals, Mapping) else ():
            if isinstance(crit, Mapping):
                ordered.extend(k for k in crit.get("tag_photo_keys") or () if isinstance(k, str))
    out: list[str] = []
    for k in ordered:
        if k in keys and k not in out:
            out.append(k)
        if len(out) >= rules.MAX_VERIFY_PHOTO_KEYS:
            break
    return out


async def submit_screen_results(claim_token: str, run_id: int, results: list[dict[str, Any]]) -> Any:
    """Store the screen findings and apply the code rule (section 4.4). Return the verify list."""

    async def body(ctx: AgentContext, conn: AsyncConnection, now: datetime) -> ToolOutput:
        data = rules.parse_model(rules.ScreenInput, {"results": results})
        claim = await load_claim(conn, claim_token, now, kind="candidate_screen")
        _check_run(claim, run_id)
        items = await _items(conn, claim.run_id)
        outside: list[str] = []
        errors: list[str] = []
        seen_items: set[int] = set()
        plan: list[tuple[dict[str, Any], rules.ScreenResult, list[Finding]]] = []
        for n, res in enumerate(data.results):
            path = f"results.{n}"
            item = items.get(res.item_id)
            if item is None:
                outside.append(f"{path}.item_id: item {res.item_id}")
                continue
            if res.listing_id != item["listing_id"]:
                outside.append(f"{path}.listing_id: listing {res.listing_id}")
                continue
            if res.item_id in seen_items:
                errors.append(f"{path}.item_id: item {res.item_id} is two times in the call.")
                continue
            seen_items.add(res.item_id)
            if item["state"] != "claimed":
                errors.append(f"{path}.item_id: item {res.item_id} has a result already.")
                continue
            sid = int(item["saved_search_id"])
            if sid not in claim.searches:
                outside.append(f"{path}.item_id: the search of item {res.item_id} is not claimed")
                continue
            split = _check_findings(claim, res.findings, [sid], path, outside, errors)
            plan.append((item, res, split[sid]))
        if outside:
            raise AgentError("not_in_claim", "An ID is not part of the claim.", details=outside)
        keys = await current_photo_keys(conn, {int(i["listing_id"]) for i, _, _ in plan})
        for item, _res, findings in plan:
            bad = unknown_photo_keys(findings, keys[int(item["listing_id"])])
            if bad:
                errors.append(f"item {item['id']}: unknown photo_key {', '.join(sorted(set(bad)))}")
        if errors:
            raise AgentError("validation_failed", "The results do not agree with the claim.", details=errors)

        no_photos_run = await read_photo_path(conn) == "P-C"
        caps = await read_caps(conn)
        outcomes: dict[int, rules.RuleOutcome] = {}
        for item, res, findings in plan:
            snap = claim.searches[int(item["saved_search_id"])]
            outcomes[int(item["id"])] = rules.code_rule(
                snap.rule_criteria, _verdicts(findings), no_photos=no_photos_run or res.photos_seen == 0
            )
            await insert_findings(
                conn,
                listing_id=int(item["listing_id"]),
                run_id=claim.run_id,
                criteria_version=snap.criteria_version,
                photo_set=str(item["photo_set"]),
                findings=findings,
            )

        # Rule 6: the verify cap counts listings of the whole run.
        already = {int(i["listing_id"]) for i in items.values() if i["verify"]}
        best: dict[int, rules.VerifyEntry] = {}
        for item, _res, _f in plan:
            out = outcomes[int(item["id"])]
            lid = int(item["listing_id"])
            if out.result == "match" and lid not in already:
                old = best.get(lid)
                if old is None or out.score_half > old.score_half:
                    best[lid] = rules.VerifyEntry(lid, out.score_half, item["list_date"])
        kept, _over = rules.select_verify(list(best.values()), cap=caps.verify_max, used=len(already))
        verify_listings = already | set(kept)

        audits: list[AuditRow] = []
        counts = {r: 0 for r in rules.RESULTS}
        for item, _res, _f in plan:
            iid = int(item["id"])
            lid = int(item["listing_id"])
            sid = int(item["saved_search_id"])
            out = outcomes[iid]
            result = out.result
            verify = False
            create, verified, not_shown = False, False, False
            if result == "match" and lid in verify_listings:
                verify = True
            elif result == "match":
                # Above the cap: a "Screen only" candidate, or low_score for a search with no must criterion.
                if rules.has_must(claim.searches[sid].rule_criteria):
                    create = True
                else:
                    result = "low_score"
            elif result == "not_shown":
                create, not_shown = True, True
            await write_candidate(
                conn,
                listing_id=lid,
                search_id=sid,
                score=out.score,
                verified=verified,
                not_shown=not_shown,
                create=create,
                now=now,
                audits=audits,
            )
            await conn.execute(
                "UPDATE core.screen_item SET state = 'screened', result = %s, verify = %s WHERE id = %s",
                (result, verify, iid),
            )
            item["state"], item["verify"], item["result"] = "screened", verify, result
            counts[result] += 1
        await conn.execute(
            """
            UPDATE jobs.agent_run
               SET items_done = (SELECT count(*) FROM core.screen_item
                                  WHERE run_id = %s AND state IN ('screened', 'verified'))
             WHERE id = %s
            """,
            (claim.run_id, claim.run_id),
        )
        # The verify list of the run: the listings that wait for the verifier.
        waiting: dict[int, list[Mapping[str, Any]]] = defaultdict(list)
        for i in items.values():
            if i["verify"] and i["state"] == "screened":
                waiting[int(i["listing_id"])].append(i)
        keys = await current_photo_keys(conn, waiting)
        verify_out = []
        for lid in sorted(waiting, key=lambda x: (-max(_score(outcomes, waiting[x])), x)):
            verify_out.append(
                {
                    "listing_id": lid,
                    "photo_keys": await _verify_photo_keys(conn, claim.run_id, lid, waiting[lid], keys[lid]),
                }
            )
        result = {"run_id": claim.run_id, "verify": verify_out, "counts": counts}
        record = {
            "job_id": claim.job_id,
            "run_id": claim.run_id,
            "arguments": {"results": [r.model_dump(mode="json") for r in data.results]},
        }
        return ToolOutput(result, rows=len(plan), record=record, audits=audits)

    return await run_tool("submit_screen_results", body, write=True)


def _score(outcomes: Mapping[int, rules.RuleOutcome], items: Sequence[Mapping[str, Any]]) -> list[int]:
    """Return the screen scores of the items in this call, or 0 for an item of an earlier call."""
    return [outcomes[int(i["id"])].score_half if int(i["id"]) in outcomes else 0 for i in items] or [0]


async def submit_verified_findings(claim_token: str, run_id: int, results: list[dict[str, Any]]) -> Any:
    """Store the verify findings and write the candidates (section 4.4)."""

    async def body(ctx: AgentContext, conn: AsyncConnection, now: datetime) -> ToolOutput:
        data = rules.parse_model(rules.VerifyInput, {"results": results})
        claim = await load_claim(conn, claim_token, now, kind="candidate_screen")
        _check_run(claim, run_id)
        items = await _items(conn, claim.run_id)
        by_listing: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for i in items.values():
            by_listing[int(i["listing_id"])].append(i)
        outside: list[str] = []
        errors: list[str] = []
        seen: set[int] = set()
        plan: list[tuple[rules.VerifyResult, list[dict[str, Any]], dict[int, list[Finding]]]] = []
        for n, res in enumerate(data.results):
            path = f"results.{n}"
            if res.listing_id not in by_listing:
                outside.append(f"{path}.listing_id: listing {res.listing_id}")
                continue
            if res.listing_id in seen:
                errors.append(f"{path}.listing_id: listing {res.listing_id} is two times in the call.")
                continue
            seen.add(res.listing_id)
            vitems = [i for i in by_listing[res.listing_id] if i["verify"] and i["state"] == "screened"]
            if not vitems:
                errors.append(
                    f"{path}.listing_id: listing {res.listing_id} is not in the verify list of the run."
                )
                continue
            sids = sorted(
                {int(i["saved_search_id"]) for i in vitems if int(i["saved_search_id"]) in claim.searches}
            )
            split = _check_findings(claim, res.findings, sids, path, outside, errors)
            plan.append((res, vitems, split))
        if outside:
            raise AgentError("not_in_claim", "An ID is not part of the claim.", details=outside)
        keys = await current_photo_keys(conn, {r.listing_id for r, _, _ in plan})
        for res, _v, _s in plan:
            bad = unknown_photo_keys(res.findings, keys[res.listing_id])
            if bad:
                errors.append(f"listing {res.listing_id}: unknown photo_key {', '.join(sorted(set(bad)))}")
        if errors:
            raise AgentError(
                "validation_failed", "The results do not agree with the verify list.", details=errors
            )

        no_photos = await read_photo_path(conn) == "P-C"
        audits: list[AuditRow] = []
        new = updated = 0
        for res, vitems, split in plan:
            for item in vitems:
                sid = int(item["saved_search_id"])
                if sid not in claim.searches:
                    continue
                snap = claim.searches[sid]
                findings = split[sid]
                await insert_findings(
                    conn,
                    listing_id=res.listing_id,
                    run_id=claim.run_id,
                    criteria_version=snap.criteria_version,
                    photo_set=str(item["photo_set"]),
                    findings=findings,
                )
                out = rules.code_rule(snap.rule_criteria, _verdicts(findings), no_photos=no_photos)
                create = out.result in ("match", "not_shown")
                done = await write_candidate(
                    conn,
                    listing_id=res.listing_id,
                    search_id=sid,
                    score=out.score,
                    verified=True,
                    not_shown=out.result == "not_shown",
                    create=create,
                    now=now,
                    audits=audits,
                )
                new += done == "new"
                updated += done == "updated"
                await conn.execute(
                    """
                    UPDATE core.screen_item SET state = 'verified', result = %s, staging_signs = %s
                     WHERE id = %s
                    """,
                    (out.result, res.staging_or_edit_signs, int(item["id"])),
                )
        result = {"new_candidates": new, "updated_candidates": updated}
        record = {
            "job_id": claim.job_id,
            "run_id": claim.run_id,
            "arguments": {"results": [r.model_dump(mode="json") for r in data.results]},
        }
        return ToolOutput(result, rows=len(plan), record=record, audits=audits)

    return await run_tool("submit_verified_findings", body, write=True)
