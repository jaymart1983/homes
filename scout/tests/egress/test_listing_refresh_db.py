"""Database tests of the listing detail refresh (2026-11-18).

Each run goes through the real framework and the real egress chain with a mock RealtyAPI host
(tests.egress.test_l9_detail_db). No test sends a request to the network.

Checks:
- The app role queues an on-demand refresh and its interactive job. The on-demand run sends one request,
  updates the old detail and adds the photos of the detail response. A second open within 24 hours
  queues nothing.
- Money guard: at 20,000 RealtyAPI credits in the period the bulk run sends no backfill request and writes
  the alert and the stop notification. Below the guard the same row runs.
"""

from __future__ import annotations

from typing import Any

import psycopg

from scout.connectors.realtyapi_redfin_client import ApiKey
from scout.core import listing_refresh as lr
from scout.jobs import listing_refresh as jobs
from tests.egress.test_l9_detail_db import FAKE_KEY, DetailMock, add_listing, l9, q, run  # noqa: F401

PHOTO = "https://ssl.cdn-redfin.com/photo/1/{size}/417/SYN_{n}.jpg"


def add_photos(count: int) -> Any:
    def edit(body: dict[str, Any]) -> None:
        body["details"]["aboveTheFold"]["mediaBrowserInfo"] = {
            "photos": [
                {
                    "displayLevel": 1,
                    "photoUrls": {
                        "fullScreenPhotoUrl": PHOTO.format(size="bigphoto", n=n),
                        "nonFullScreenPhotoUrl": PHOTO.format(size="mbpaddedwide", n=n),
                    },
                }
                for n in range(count)
            ]
        }

    return edit


async def app_request(env: dict[str, Any], listing_id: int) -> dict[str, Any] | None:
    """Call the on-demand request as the role scout_app, as the API does."""
    async with await psycopg.AsyncConnection.connect(env["dsn"], autocommit=True) as conn:
        await conn.execute("SET ROLE scout_app")
        return await lr.request_on_demand(conn, listing_id, "user:1")


async def test_an_on_demand_refresh_adds_the_new_photos_once_a_day(l9: dict[str, Any]) -> None:  # noqa: F811
    lid = add_listing(l9, "990950001", status="pending")
    with psycopg.connect(l9["dsn"], autocommit=True) as conn:
        conn.execute(
            "INSERT INTO core.listing_detail (listing_id, fetched_at, source_id, created_by, updated_by) "
            "VALUES (%s, now() - interval '5 days', %s, 'l9-test', 'l9-test')",
            (lid, l9["detail_source"]),
        )
        for n in range(2):
            conn.execute(
                "INSERT INTO core.listing_photo"
                " (listing_id, seq, url_medium, source_id, created_by, updated_by)"
                " VALUES (%s, %s, %s, %s, 'l9-test', 'l9-test')",
                (lid, n, PHOTO.format(size="islphoto", n=n), l9["search_source"]),
            )
    state = await app_request(l9, lid)
    assert state is not None and state["state"] == "queued" and state["queued_now"] is True
    assert state["reason"] == "few_photos"
    assert q(l9["dsn"], "SELECT queue_name, args->>'connector' FROM jobs.procrastinate_jobs") == [
        ("interactive", lr.NOW_CONNECTOR_KEY)
    ]

    mock = DetailMock(edits={"990950001": add_photos(12)})
    result = await run(l9["worker"], mock, jobs.RefreshNowConnector(api_key=ApiKey(FAKE_KEY)))
    assert result.outcome == "ok" and mock.pids == ["990950001"]
    assert q(
        l9["dsn"],
        "SELECT state, photos_before, photos_after FROM jobs.listing_refresh WHERE listing_id = %s",
        lid,
    ) == [("done", 2, 12)]
    assert q(
        l9["dsn"],
        "SELECT fetched_at > now() - interval '5 minutes' FROM core.listing_detail WHERE listing_id = %s",
        lid,
    ) == [(True,)]
    assert q(
        l9["dsn"], "SELECT count(*) FROM core.listing_photo WHERE listing_id = %s AND gone_at IS NULL", lid
    ) == [(12,)]

    # A second open within 24 hours queues nothing.
    again = await app_request(l9, lid)
    assert again is not None and again["state"] == "done" and again["queued_now"] is False


async def test_the_bulk_run_stops_at_the_monthly_guard(l9: dict[str, Any]) -> None:  # noqa: F811
    lid = add_listing(l9, "990950002")
    with psycopg.connect(l9["dsn"], autocommit=True) as conn:
        # The migration 1380 queues the backfill rows on deploy.
        conn.execute(
            "INSERT INTO jobs.listing_refresh (listing_id, reason, mode, priority, requested_by) "
            "VALUES (%s, 'no_detail', 'backfill', 1, 'backfill')",
            (lid,),
        )
        # 20,000 RealtyAPI credits this period on the Zillow provider. The Redfin budget has room.
        conn.execute(
            "INSERT INTO jobs.provider_usage (provider_key, day, requests, credits) "
            "VALUES ('realtyapi-zillow', (now() AT TIME ZONE 'America/Denver')::date, 20000, 20000)"
        )
    mock = DetailMock()
    result = await run(l9["worker"], mock, jobs.RefreshBulkConnector(api_key=ApiKey(FAKE_KEY)))
    assert result.outcome == "ok" and mock.pids == []
    assert q(
        l9["dsn"], "SELECT state, reason, mode, priority FROM jobs.listing_refresh WHERE listing_id = %s", lid
    ) == [("queued", "no_detail", "backfill", lr.PRIORITY_BACKFILL_EMPTY)]
    levels = q(
        l9["dsn"], "SELECT refs->>'level' FROM ops.notification WHERE kind = %s ORDER BY 1", lr.ALERT_KIND
    )
    assert levels == [("alert",), ("stop",)]

    q(l9["dsn"], "DELETE FROM jobs.provider_usage WHERE provider_key = 'realtyapi-zillow' RETURNING 1")
    result = await run(l9["worker"], mock, jobs.RefreshBulkConnector(api_key=ApiKey(FAKE_KEY)))
    assert result.outcome == "ok" and mock.pids == ["990950002"]
    assert q(l9["dsn"], "SELECT state FROM jobs.listing_refresh WHERE listing_id = %s", lid) == [("done",)]
