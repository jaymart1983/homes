"""State of the old send_to_scout submissions (PLAN.md section 4.4, work package SUB-01).

AIR-PLAN decision D1 removed the tool send_to_scout, its parser and its review handlers. /mcp is read-only.
The tables core.submission and core.submission_item stay. The event maintenance
(scout.connectors.events_maintain) still finishes the review items of old event submissions.
So it calls refresh_state().
"""

from __future__ import annotations

from psycopg import AsyncConnection


async def refresh_state(conn: AsyncConnection, submission_id: int) -> str:
    """Set the state of a parsed submission from the results of its items. Return the state.

    - an open review item and an applied item: partly_applied
    - an open review item and no applied item: in_review
    - no open review item and an applied or accepted item: applied
    - else: rejected
    """
    cur = await conn.execute(
        """
        SELECT count(*) FILTER (WHERE i.result IN ('applied', 'accepted')),
               count(*) FILTER (WHERE i.result = 'review' AND r.state = 'open')
          FROM core.submission_item i
          LEFT JOIN ops.review_item r ON r.id = i.review_item_id
         WHERE i.submission_id = %s
        """,
        (submission_id,),
    )
    row = await cur.fetchone()
    applied, open_review = (int(row[0]), int(row[1])) if row else (0, 0)
    cur = await conn.execute("SELECT state FROM core.submission WHERE id = %s FOR UPDATE", (submission_id,))
    srow = await cur.fetchone()
    if srow is None or srow[0] == "failed":
        return "failed"
    if open_review:
        state = "partly_applied" if applied else "in_review"
    elif applied:
        state = "applied"
    else:
        state = "rejected"
    await conn.execute("UPDATE core.submission SET state = %s WHERE id = %s", (state, submission_id))
    return state
