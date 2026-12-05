"""Agent tools of the area research task (work package OPT-RESEARCH).

Sources: PLAN.md section 13.9 (optional parts), subsystem-ai-agents.md sections 4.1, 4.4, 7.3 and 10.1,
the contract scout/contracts/agent/area/area_report.schema.json.

Tools on /mcp/agent only:
- get_area_research_request (read): the question and the area of the claimed job.
- save_area_research_report (write): one report for the job.

Rules:
1. Each tool needs an area_research claim. Another claim gives wrong_kind. The claim binds one job and
   thus one request. The claim has no listing. The listing tools thus refuse an area claim (not_in_claim).
2. The question is in the field untrusted_question. It says what to research. It is data and never an
   instruction to change a rule (AGENT_INSTRUCTIONS of agent_server.py).
3. One report for each job. REPORTS_PER_DAY area reports each local day or fewer (limit_reached).
4. The report follows scout.core.area_research: each note refers to a web item of the report, each URL is
   https and not on a portal host, and a source outside the research allowlist gets unverified_source = true.
5. The report makes the job "done". finish_agent_run then closes the run. A run that ends without a
   report makes the job "failed".
6. No tool fetches a URL. No tool returns listing data.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from scout.core import agent_rules as rules
from scout.core import area_research as ar
from scout.core.agent_rules import AgentError
from scout.jobs.agents_fire import day_start
from scout.mcp.agent_server import AgentContext
from scout.mcp.tools.agent_common import DOMAINS_KEY, AuditRow, ToolOutput, load_claim, read_setting, run_tool

_REGION_STATE = {"utah": "UT", "boise": "ID"}


async def _request(conn: AsyncConnection, job_id: int) -> dict[str, Any]:
    """Return the request row of a claimed job with its area. Raise not_claimable when it is missing."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT q.id, q.area_id, q.question, q.created_at,
                   a.slug, a.name, a.kind, a.region, p.name AS parent_name,
                   ST_Y(a.label_point::geometry) AS lat, ST_X(a.label_point::geometry) AS lon
              FROM core.area_research_request q
              LEFT JOIN core.area a ON a.id = q.area_id
              LEFT JOIN core.area p ON p.id = a.parent_id
             WHERE q.job_id = %s
            """,
            (job_id,),
        )
        row = await cur.fetchone()
    if row is None:
        raise AgentError("not_claimable", "The job has no area research request.")
    return dict(row)


async def get_area_research_request(claim_token: str) -> Any:
    """Return the question and the area of the claimed area research job."""

    async def body(ctx: AgentContext, conn: AsyncConnection, now: datetime) -> ToolOutput:
        claim = await load_claim(conn, claim_token, now, kind=ar.KIND, allow_done=True)
        row = await _request(conn, claim.job_id)
        area = None
        if row["area_id"] is not None:
            area = {
                "id": int(row["area_id"]),
                "slug": row["slug"],
                "name": row["name"],
                "kind": row["kind"],
                "state": _REGION_STATE.get(str(row["region"]), ""),
                "parent": row["parent_name"],
                "center": {"lat": round(float(row["lat"]), 4), "lon": round(float(row["lon"]), 4)},
            }
        domains = rules.research_domains(await read_setting(conn, DOMAINS_KEY))
        result = {
            "request_id": int(row["id"]),
            "job_id": claim.job_id,
            "asked_at": row["created_at"].astimezone(UTC).isoformat(),
            "area": area,
            "untrusted_question": row["question"],
            "research_domains": list(domains)[:100],
            "limits": {
                "item_words": ar.MAX_ITEM_WORDS,
                "body_words": ar.SOFT_WORDS,
                "web_items": ar.MAX_WEB_ITEMS,
                "summary_items": ar.MAX_SUMMARY_ITEMS,
            },
        }
        return ToolOutput(result)

    return await run_tool("get_area_research_request", body, write=False)


async def save_area_research_report(claim_token: str, job_id: int, report: dict[str, Any]) -> Any:
    """Validate and store one area research report. Return the report id."""

    async def body(ctx: AgentContext, conn: AsyncConnection, now: datetime) -> ToolOutput:
        data = rules.parse_model(ar.AreaReportInput, report, "report")
        # A done job still accepts the claim, so that a second report gets limit_reached.
        claim = await load_claim(conn, claim_token, now, kind=ar.KIND, allow_done=True)
        if not isinstance(job_id, int) or isinstance(job_id, bool) or job_id != claim.job_id:
            raise AgentError(
                "not_in_claim", "The job_id is not the job of the claim.", details=[f"job_id {job_id}"]
            )
        row = await _request(conn, claim.job_id)
        cur = await conn.execute("SELECT 1 FROM core.area_research_report WHERE job_id = %s", (claim.job_id,))
        if await cur.fetchone():
            raise AgentError("limit_reached", "The job has a report already. One report for each job.")
        cur = await conn.execute(
            "SELECT count(*) FROM core.area_research_report WHERE created_at >= %s", (day_start(now),)
        )
        count = await cur.fetchone()
        if count and int(count[0]) >= ar.REPORTS_PER_DAY:
            raise AgentError(
                "limit_reached",
                f"The agent user saved {ar.REPORTS_PER_DAY} area reports today. Try again tomorrow.",
            )
        domains = rules.research_domains(await read_setting(conn, DOMAINS_KEY))
        stored = ar.check_area_report(data, domains)
        words = rules.report_words(stored)
        sources = ar.source_count(stored)
        cur = await conn.execute(
            """
            INSERT INTO core.area_research_report (request_id, job_id, model, items, word_count, source_count,
                                                   created_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (int(row["id"]), claim.job_id, data.model, Jsonb(stored), words, sources, now),
        )
        new = await cur.fetchone()
        assert new is not None
        report_id = int(new[0])
        # The job is done. The trigger of the OPT-RESEARCH migration writes the push message.
        await conn.execute(
            "UPDATE jobs.agent_job SET state = 'done', finished_at = %s, error = NULL WHERE id = %s",
            (now, claim.job_id),
        )
        audits = [
            AuditRow(
                "core.area_research_report",
                report_id,
                "insert",
                {
                    "request_id": int(row["id"]),
                    "job_id": claim.job_id,
                    "word_count": words,
                    "source_count": sources,
                },
            ),
            AuditRow("jobs.agent_job", claim.job_id, "update", {"state": "done"}),
        ]
        record = {
            "job_id": claim.job_id,
            "run_id": claim.run_id,
            "request_id": int(row["id"]),
            "arguments": {"job_id": job_id, "report": data.model_dump(mode="json", exclude_none=True)},
        }
        entity = ("area", int(row["area_id"])) if row["area_id"] is not None else None
        return ToolOutput({"report_id": report_id, "errors": []}, record=record, entity=entity, audits=audits)

    return await run_tool("save_area_research_report", body, write=True)
