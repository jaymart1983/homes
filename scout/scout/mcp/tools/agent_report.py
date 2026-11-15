"""Agent report tool save_research_report (work package AG-4b).

Sources: subsystem-ai-agents.md sections 4.4, 7.2, 7.3 and 7.5, PLAN.md section 13.7 row AG-4b.

Rules:
1. Only a favorite_research claim. The job_id must be the job of the claim (not_in_claim).
2. One report for each job. 10 reports each local day or fewer for the agent user (limit_reached).
3. The report follows the contract (report.schema.json) and the server rules of scout.core.agent_rules:
   body 1,800 words or fewer, 60 web items or fewer, each item text 40 words or fewer, each photo_key in
   the current photo set of the listing, each refs key in the listing context, each web item with an
   https URL and an access date, and no portal URL.
4. A source on the research allowlist (setting agents.research_domains) is stored as a link.
   A source on another domain is stored with unverified_source = true.
5. The report makes the job "done". finish_agent_run then closes the run.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from scout.core import agent_rules as rules
from scout.core.agent_rules import AgentError
from scout.jobs.agents_fire import day_start
from scout.mcp.agent_server import AgentContext
from scout.mcp.tools.agent_common import (
    DOMAINS_KEY,
    AuditRow,
    ToolOutput,
    current_photo_keys,
    load_claim,
    read_setting,
    run_tool,
)
from scout.mcp.tools.agent_review import listing_context


async def save_research_report(claim_token: str, job_id: int, report: dict[str, Any]) -> Any:
    """Validate and store one research report (section 4.4). Return the report id."""

    async def body(ctx: AgentContext, conn: AsyncConnection, now: datetime) -> ToolOutput:
        data = rules.parse_model(rules.ReportInput, report, "report")
        # A done job still accepts the claim, so that a second report gets limit_reached.
        claim = await load_claim(conn, claim_token, now, kind="favorite_research", allow_done=True)
        if not isinstance(job_id, int) or isinstance(job_id, bool) or job_id != claim.job_id:
            raise AgentError(
                "not_in_claim", "The job_id is not the job of the claim.", details=[f"job_id {job_id}"]
            )
        assert claim.listing_id is not None
        cur = await conn.execute("SELECT 1 FROM core.research_report WHERE job_id = %s", (claim.job_id,))
        if await cur.fetchone():
            raise AgentError("limit_reached", "The job has a report already. One report for each job.")
        # Only the agent tools write research reports.
        cur = await conn.execute(
            "SELECT count(*) FROM core.research_report WHERE created_at >= %s", (day_start(now),)
        )
        row = await cur.fetchone()
        if row and int(row[0]) >= rules.REPORTS_PER_DAY:
            raise AgentError(
                "limit_reached",
                f"The agent user saved {rules.REPORTS_PER_DAY} reports today. Try again tomorrow.",
            )
        keys = (await current_photo_keys(conn, [claim.listing_id]))[claim.listing_id]
        context = await listing_context(conn, claim.listing_id)
        domains = rules.research_domains(await read_setting(conn, DOMAINS_KEY))
        stored = rules.check_report(
            data,
            rules.ReportCheck(photo_keys=frozenset(keys), context_keys=frozenset(context), domains=domains),
        )
        words = rules.report_words(stored)
        sources = rules.source_count(stored)
        cur = await conn.execute(
            """
            INSERT INTO core.research_report (listing_id, job_id, model, photo_set, items, word_count,
                                              source_count, created_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (claim.listing_id, claim.job_id, data.model, data.photo_set, Jsonb(stored), words, sources, now),
        )
        new = await cur.fetchone()
        assert new is not None
        report_id = int(new[0])
        # The job is done. The trigger of AG-12 writes the "Research ready" message.
        await conn.execute(
            "UPDATE jobs.agent_job SET state = 'done', finished_at = %s, error = NULL WHERE id = %s",
            (now, claim.job_id),
        )
        await conn.execute(
            "UPDATE jobs.agent_run SET items_done = items_claimed WHERE id = %s", (claim.run_id,)
        )
        audits = [
            AuditRow(
                "core.research_report",
                report_id,
                "insert",
                {
                    "listing_id": claim.listing_id,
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
            "arguments": {"job_id": job_id, "report": data.model_dump(mode="json", exclude_none=True)},
        }
        return ToolOutput(
            {"report_id": report_id, "errors": []},
            record=record,
            entity=("listing", claim.listing_id),
            audits=audits,
        )

    return await run_tool("save_research_report", body, write=True)
