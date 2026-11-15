"""AG-5 tests of the run manifest route against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

The module makes its own database with the fixtures of test_ag_4b_tools_db.py. The agent tools make the
claim. The tests then read GET /agent/m/<token> through the app.

Acceptance checks (PLAN.md section 13.7 row AG-5, subsystem-ai-agents.md section 12 row AG-5):
- The token works 10 times, then gives 403. An expired token gives 403.
- The manifest holds only claimed listings. It validates against the AG-0 manifest schema.
- Photo URLs expire with the lease. Each photo URL is an agent URL. No photo URL is a keep URL.
- A 40-listing manifest is under 1 MB.
- Agent photo URLs are signed only for listings that pass the detail filter.
- Only a listing that passes verify becomes a core.candidate row. The candidate then gets keep URLs in
  the UI. A screened listing with no candidate row gets no keep URL.
The Worker part (agent request 2,501, 0 R2 objects) is in ops/cloudflare/img-proxy/test/agent.test.js.
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import psycopg
import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, FormatChecker

from scout.api import agent_manifest as am
from scout.api import photos
from scout.api.app import create_app
from scout.api.config import Settings
from scout.mcp.tools import agent_jobs, agent_review, agent_screen
from tests.app.conftest import ORIGIN
from tests.app.test_ag_4b_tools_db import (  # noqa: F401 - fixtures of the AG-4b module
    ERROR_V,
    Agent,
    _clean,
    agent,
    candidate_job,
    criteria,
    db,
    favorite_job,
    finding,
    listing_ids,
    photo_key,
    pool_items,
    screen_result,
    settings,
    su,
)

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "agent"
MANIFEST_V = Draft202012Validator(
    json.loads((CONTRACT / "manifest.schema.json").read_text()), format_checker=FormatChecker()
)
KEY = bytes(range(32))
KEY_TEXT = base64.b64encode(KEY).decode()


@pytest.fixture(scope="module")
def client(settings: Settings) -> Iterator[TestClient]:  # noqa: F811
    with TestClient(create_app(settings), base_url=ORIGIN) as c:
        yield c


@pytest.fixture(autouse=True)
def _proxy(client: TestClient) -> Iterator[None]:
    """Each test starts with a photo proxy key in the app and in the agent tools."""
    config = photos.load_proxy_config({"SCOUT_IMG_PROXY_KEY": KEY_TEXT})
    client.app.state.img_proxy = config  # type: ignore[attr-defined]
    agent_review.set_proxy_config(config)
    yield
    agent_review.set_proxy_config(None)


def path_of(manifest_url: str) -> str:
    assert manifest_url.startswith(f"{ORIGIN}/agent/m/")
    return urlsplit(manifest_url).path


def get_manifest(client: TestClient, manifest_url: str) -> dict[str, Any]:
    r = client.get(path_of(manifest_url))
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/json"
    assert r.headers["cache-control"] == "no-store"
    assert "cdn-redfin.com" not in r.text.lower()
    body = r.json()
    MANIFEST_V.validate(body)
    return body


def refused(client: TestClient, path: str, status: int, code: str) -> None:
    r = client.get(path)
    assert r.status_code == status, r.text
    assert r.headers["cache-control"] == "no-store"
    payload = r.json()
    ERROR_V.validate(payload)
    assert payload["error"]["code"] == code, payload


def candidate_claim(agent: Agent, su, main: int, backlog: int = 0) -> dict[str, Any]:  # noqa: F811
    """Queue items, start a candidate job and claim the items. Return the claim data."""
    lids = listing_ids(su)
    job = candidate_job(su)
    items = pool_items(su, lids[:main], 1, "new")
    if backlog:
        items += pool_items(su, lids[main : main + backlog], 2, "backlog")
    start = agent.ok(agent_jobs.start_agent_job, job_id=job, task="candidates")
    claim = agent.ok(agent_jobs.claim_screen_batch, claim_token=start["claim_token"], max_items=40)
    assert len(claim["items"]) == main + backlog
    return {
        "job": job,
        "token": start["claim_token"],
        "run_id": start["run_id"],
        "lease_until": datetime.fromisoformat(start["lease_until"]),
        "items": claim["items"],
        "url": claim["manifest_url"],
        "lids": lids,
    }


def check_agent_url(url: str, size: str, source: str, lease_until: datetime) -> None:
    """Check that the URL is the agent URL of the source photo and that it expires at the lease end."""
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    assert parts.netloc == "img.scoutguide.net" and parts.path.startswith(f"/r/{size}/photo/")
    assert query["a"] == ["1"]
    expiry = int(query["e"][0])
    assert expiry == int(lease_until.timestamp())
    path = photos.source_path(source)
    assert path is not None and parts.path == f"/r/{size}{path}"
    assert query["s"] == [photos.url_signature(KEY, "agent", size, path, expiry)]
    for purpose in ("view", "keep"):
        assert query["s"] != [photos.url_signature(KEY, purpose, size, path, expiry)]


# The manifest of a candidate run -------------------------------------------------------------------------


def test_candidate_manifest_40_listings(client: TestClient, agent: Agent, su) -> None:  # noqa: F811
    su.execute(
        """
        INSERT INTO core.preference_item (topic, statement, polarity, strength, created_by, updated_by)
        SELECT key, 'They like a quiet street.', 'likes', 2, 'test', 'test' FROM core.note_topic LIMIT 1
        """
    )
    try:
        c = candidate_claim(agent, su, main=30, backlog=10)
        r = client.get(path_of(c["url"]))
        assert r.status_code == 200, r.text
        # A 40-listing manifest is under 1 MB. Each listing has 60 photos and a text of 6,000 characters.
        assert len(r.content) < 1_000_000
        m = get_manifest(client, c["url"])
    finally:
        su.execute("DELETE FROM core.preference_item WHERE created_by = 'test'")
    assert m["contract_version"] == 1 and m["kind"] == "candidate_screen"
    assert m["job_id"] == c["job"] and m["run_id"] == c["run_id"] and m["photo_path"] == "P-A"
    assert datetime.fromisoformat(m["lease_until"]) == c["lease_until"]
    # Only the claimed listings.
    claimed = {i["listing_id"] for i in c["items"]}
    assert len(claimed) == 40
    assert {x["listing_id"] for x in m["listings"]} == claimed
    assert c["lids"][40] not in {x["listing_id"] for x in m["listings"]}
    # The searches of the claim, with the criteria of the run.
    assert [s["saved_search_id"] for s in m["searches"]] == [1, 2]
    assert [k["key"] for k in m["searches"][0]["criteria"]] == ["big_windows", "mountain_view"]
    item_of = {i["listing_id"]: i["item_id"] for i in c["items"]}
    counts = set()
    for x in m["listings"]:
        lid = x["listing_id"]
        assert [s["item_id"] for s in x["screen_items"]] == [item_of[lid]]
        s = x["screen_items"][0]
        assert s["saved_search_id"] == (1 if lid in c["lids"][:30] else 2)
        assert s["reason"] == ("new" if lid in c["lids"][:30] else "backlog")
        assert s["code_signals"]["big_windows"]["tag_photo_keys"] == [photo_key(lid, 5)]
        assert 5000 < len(x["untrusted_listing_text"]) <= 6000
        assert x["context"]["flood.zone"] == "X"
        assert len(x["history"]) == 30
        counts.add(len(x["photos"]))
        assert [p["seq"] for p in x["photos"]] == list(range(len(x["photos"])))
        for p in x["photos"][:3]:
            assert p["photo_key"] == photo_key(lid, p["seq"])
            stem = f"{100000 + lid}_{p['seq']}_1.jpg"
            check_agent_url(
                p["medium_url"],
                "m",
                f"https://ssl.cdn-redfin.com/photo/48/islphoto/123/genIslnoResize.{stem}",
                c["lease_until"],
            )
            check_agent_url(
                p["large_url"],
                "l",
                f"https://ssl.cdn-redfin.com/photo/48/bigphoto/123/{stem}",
                c["lease_until"],
            )
        # photo_count shows the full count. The agent sees each cut.
        assert x["photo_count"] == 60
    # The size rule cuts each photo list to the same length. The contact sheets need 20 or more.
    cap = counts.pop()
    assert not counts and 20 <= cap < 60
    # The listing manifest gives the full photo list of one cut listing.
    lid = c["lids"][0]
    whole = get_manifest(client, f"{c['url']}/{lid}")
    assert whole["kind"] == "candidate_screen" and whole["run_id"] == c["run_id"]
    assert [x["listing_id"] for x in whole["listings"]] == [lid]
    one = whole["listings"][0]
    assert one["photo_count"] == len(one["photos"]) == 60
    assert [p["seq"] for p in one["photos"]] == list(range(60))
    cut = next(x for x in m["listings"] if x["listing_id"] == lid)
    assert one["photo_set"] == cut["photo_set"] and one["screen_items"] == cut["screen_items"]
    assert one["photos"][:cap] == cut["photos"]
    assert [s["saved_search_id"] for s in whole["searches"]] == [1]
    check_agent_url(
        one["photos"][59]["large_url"],
        "l",
        f"https://ssl.cdn-redfin.com/photo/48/bigphoto/123/{100000 + lid}_59_1.jpg",
        c["lease_until"],
    )
    counts_row = su.execute(
        "SELECT manifest_downloads, photo_page_downloads FROM jobs.agent_run WHERE id = %s", (c["run_id"],)
    ).fetchone()
    # The listing manifest has its own count. It does not use a manifest download.
    assert counts_row == (2, 1)
    assert m["household_preferences"] == [
        {
            "id": m["household_preferences"][0]["id"],
            "person_user_id": None,
            "topic": m["household_preferences"][0]["topic"],
            "statement": "They like a quiet street.",
            "polarity": "likes",
            "strength": 2,
        }
    ]


def test_small_manifest_has_each_photo(client: TestClient, agent: Agent, su) -> None:  # noqa: F811
    c = candidate_claim(agent, su, main=3)
    m = get_manifest(client, c["url"])
    assert [len(x["photos"]) for x in m["listings"]] == [60, 60, 60]
    assert [x["photo_count"] for x in m["listings"]] == [60, 60, 60]
    assert "household_preferences" not in m or m["household_preferences"] == []
    assert m["listings"][0]["photos"][5]["room_tag"] == "Living"
    # The photo set is the value that the findings store.
    rows = asyncio.run(_photo_rows(agent, c["lids"][0]))
    assert m["listings"][0]["photo_set"] == agent_review.photo_set_of(rows)


async def _photo_rows(agent: Agent, lid: int) -> list[dict[str, Any]]:  # noqa: F811
    async with await psycopg.AsyncConnection.connect(agent.info) as conn:
        return await agent_review.listing_photos(conn, lid)


def test_one_listing_in_two_searches_has_two_screen_items(client: TestClient, agent: Agent, su) -> None:  # noqa: F811
    lids = listing_ids(su)
    job = candidate_job(su)
    a = pool_items(su, lids[:2], 1, "new")
    b = pool_items(su, lids[:1], 2, "new")
    start = agent.ok(agent_jobs.start_agent_job, job_id=job, task="candidates")
    claim = agent.ok(agent_jobs.claim_screen_batch, claim_token=start["claim_token"], max_items=40)
    m = get_manifest(client, claim["manifest_url"])
    assert [x["listing_id"] for x in m["listings"]] == lids[:2]
    assert [s["item_id"] for s in m["listings"][0]["screen_items"]] == sorted([a[0], b[0]])
    assert [s["saved_search_id"] for s in m["listings"][0]["screen_items"]] == [1, 2]
    assert [s["saved_search_id"] for s in m["searches"]] == [1, 2]


# Token rules ---------------------------------------------------------------------------------------------


def test_token_works_10_times_then_403(client: TestClient, agent: Agent, su) -> None:  # noqa: F811
    c = candidate_claim(agent, su, main=2)
    for n in range(1, am.MAX_DOWNLOADS + 1):
        assert client.get(path_of(c["url"])).status_code == 200, f"download {n}"
    assert am.MAX_DOWNLOADS == 10
    refused(client, path_of(c["url"]), 403, "limit_reached")
    refused(client, path_of(c["url"]), 403, "limit_reached")
    count = su.execute(
        "SELECT manifest_downloads FROM jobs.agent_run WHERE id = %s", (c["run_id"],)
    ).fetchone()
    assert count[0] == 10


def test_listing_manifest_rules(client: TestClient, agent: Agent, su) -> None:  # noqa: F811
    c = candidate_claim(agent, su, main=2)
    path = path_of(c["url"])
    lid = c["lids"][0]
    m = get_manifest(client, f"{c['url']}/{lid}")
    assert [x["listing_id"] for x in m["listings"]] == [lid] and m["listings"][0]["photo_count"] == 60
    # Only a listing of the claim. A bad listing part gets a refusal and no database read.
    refused(client, f"{path}/{c['lids'][5]}", 403, "not_in_claim")
    refused(client, f"{path}/0", 403, "not_in_claim")
    refused(client, f"{path}/abc", 403, "not_in_claim")
    refused(client, "/agent/m/" + "A" * 43 + f"/{lid}", 403, "lease_expired")
    # The listing manifest has its own limit.
    su.execute(
        "UPDATE jobs.agent_run SET photo_page_downloads = %s WHERE id = %s", (am.MAX_PHOTO_PAGES, c["run_id"])
    )
    refused(client, f"{path}/{lid}", 403, "limit_reached")
    assert client.get(path).status_code == 200
    # A used token stops the listing manifest too.
    su.execute(
        "UPDATE jobs.agent_run SET photo_page_downloads = 0, manifest_downloads = %s WHERE id = %s",
        (am.MAX_DOWNLOADS, c["run_id"]),
    )
    refused(client, f"{path}/{lid}", 403, "limit_reached")
    # The lease ends.
    su.execute("UPDATE jobs.agent_run SET manifest_downloads = 0 WHERE id = %s", (c["run_id"],))
    su.execute(
        "UPDATE jobs.agent_job SET lease_until = now() - interval '1 second' WHERE id = %s", (c["job"],)
    )
    refused(client, f"{path}/{lid}", 403, "lease_expired")
    count = su.execute(
        "SELECT manifest_downloads, photo_page_downloads FROM jobs.agent_run WHERE id = %s", (c["run_id"],)
    ).fetchone()
    # A refused request does not count.
    assert count == (0, 0)


def test_expired_and_wrong_tokens_get_403(client: TestClient, agent: Agent, su) -> None:  # noqa: F811
    c = candidate_claim(agent, su, main=2)
    path = path_of(c["url"])
    # A wrong token, a token with a bad form and the claim token are not manifest tokens.
    refused(client, "/agent/m/" + "A" * 43, 403, "lease_expired")
    refused(client, "/agent/m/short", 403, "lease_expired")
    refused(client, "/agent/m/" + "A" * 300, 403, "lease_expired")
    refused(client, f"/agent/m/{c['token']}", 403, "lease_expired")
    assert client.post(path).status_code == 405
    # The lease ends.
    su.execute(
        "UPDATE jobs.agent_job SET lease_until = now() - interval '1 second' WHERE id = %s", (c["job"],)
    )
    refused(client, path, 403, "lease_expired")
    su.execute("UPDATE jobs.agent_job SET lease_until = now() + interval '1 hour' WHERE id = %s", (c["job"],))
    assert client.get(path).status_code == 200
    # The owner pauses the agents.
    su.execute("UPDATE ops.setting SET value = 'true'::jsonb WHERE key = 'agents.paused'")
    refused(client, path, 403, "paused")
    su.execute("UPDATE ops.setting SET value = 'false'::jsonb WHERE key = 'agents.paused'")
    # The run ends. The token stops.
    agent.ok(agent_jobs.finish_agent_run, claim_token=c["token"], outcome="stopped", note="Test.")
    refused(client, path, 403, "lease_expired")
    # A refused request does not count as a download.
    count = su.execute(
        "SELECT manifest_downloads FROM jobs.agent_run WHERE id = %s", (c["run_id"],)
    ).fetchone()
    assert count[0] == 1


def test_new_claim_stops_the_old_manifest(client: TestClient, agent: Agent, su) -> None:  # noqa: F811
    lids = listing_ids(su)
    job = favorite_job(su, lids[2])
    first = agent.ok(agent_jobs.start_agent_job, job_id=job, task="favorite")
    assert client.get(path_of(first["manifest_url"])).status_code == 200
    # The lease ends and the repair job queues the job again. A new session claims it.
    su.execute(
        "UPDATE jobs.agent_job SET state = 'queued', lease_until = NULL, claim_token_hash = NULL"
        " WHERE id = %s",
        (job,),
    )
    second = agent.ok(agent_jobs.start_agent_job, job_id=job, task="favorite")
    assert second["manifest_url"] != first["manifest_url"]
    refused(client, path_of(first["manifest_url"]), 403, "lease_expired")
    assert get_manifest(client, second["manifest_url"])["run_id"] == second["run_id"]


def test_candidate_manifest_before_the_claim_has_no_listing(client: TestClient, agent: Agent, su) -> None:  # noqa: F811
    job = candidate_job(su)
    start = agent.ok(agent_jobs.start_agent_job, job_id=job, task="candidates")
    # claim_screen_batch with an empty pool gives no manifest URL. The token of the run still exists.
    claim = agent.ok(agent_jobs.claim_screen_batch, claim_token=start["claim_token"], max_items=5)
    assert claim["items"] == [] and claim["manifest_url"] is None
    from scout.core import agent_rules as rules

    token = rules.manifest_token(agent.settings.session_key, start["claim_token"])
    refused(client, f"/agent/m/{token}", 409, "not_claimable")
    count = su.execute("SELECT manifest_downloads FROM jobs.agent_run WHERE id = %s", (start["run_id"],))
    assert count.fetchone()[0] == 0


# The manifest of a favorite run --------------------------------------------------------------------------


def test_favorite_manifest(client: TestClient, agent: Agent, su) -> None:  # noqa: F811
    lids = listing_ids(su)
    job = favorite_job(su, lids[7])
    start = agent.ok(agent_jobs.start_agent_job, job_id=job, task="favorite")
    m = get_manifest(client, start["manifest_url"])
    assert m["kind"] == "favorite_research" and m["job_id"] == job and m["run_id"] == start["run_id"]
    assert m["searches"] == [] and "household_preferences" not in m
    assert [x["listing_id"] for x in m["listings"]] == [lids[7]]
    listing = m["listings"][0]
    assert "screen_items" not in listing and len(listing["photos"]) == 60
    lease = datetime.fromisoformat(start["lease_until"])
    assert timedelta(hours=1, minutes=59) < lease - datetime.now(UTC) <= timedelta(hours=2)
    stem = f"{100000 + lids[7]}_0_1.jpg"
    check_agent_url(
        listing["photos"][0]["medium_url"],
        "m",
        f"https://ssl.cdn-redfin.com/photo/48/islphoto/123/genIslnoResize.{stem}",
        lease,
    )
    # A favorite is a kept listing in the UI. The manifest still has agent URLs only (checked above).
    # A photo with no large source URL gets the medium URL in both fields.
    su.execute("UPDATE core.listing_photo SET url_large = NULL WHERE listing_id = %s AND seq = 1", (lids[7],))
    # A photo with no key gets no entry. A check of core.listing_photo refuses a source URL on another host.
    su.execute("UPDATE core.listing_photo SET photo_key = NULL WHERE listing_id = %s AND seq = 3", (lids[7],))
    try:
        again = get_manifest(client, start["manifest_url"])["listings"][0]["photos"]
        assert [p["seq"] for p in again[:4]] == [0, 1, 2, 4]
        assert again[1]["large_url"] == again[1]["medium_url"]
        assert "/r/m/photo/" in again[1]["large_url"]
    finally:
        su.execute(
            """
            UPDATE core.listing_photo
               SET url_large = 'https://ssl.cdn-redfin.com/photo/48/bigphoto/123/'
                               || (100000 + listing_id) || '_' || seq || '_1.jpg',
                   url_medium = 'https://ssl.cdn-redfin.com/photo/48/islphoto/123/genIslnoResize.'
                               || (100000 + listing_id) || '_' || seq || '_1.jpg',
                   photo_key = (100000 + listing_id) || '_' || seq || '_1'
             WHERE listing_id = %s
            """,
            (lids[7],),
        )


# Photo rules ---------------------------------------------------------------------------------------------


def test_no_photo_url_outside_the_detail_filter(client: TestClient, agent: Agent, su) -> None:  # noqa: F811
    c = candidate_claim(agent, su, main=3)
    low = c["lids"][1]
    su.execute(
        "INSERT INTO ops.setting (key, value, updated_by)"
        " VALUES ('listings.detail_filter', '{\"min_sqft\": 2500}', 't')"
    )
    su.execute("UPDATE core.listing SET sqft = 1200 WHERE id = %s", (low,))
    try:
        m = get_manifest(client, c["url"])
        by_id = {x["listing_id"]: x for x in m["listings"]}
        # The listing below the square-feet minimum stays in the manifest, with its facts and no photo URL.
        assert by_id[low]["photos"] == [] and by_id[low]["facts"]["sqft"] == 1200
        # The filter is not a cut. The listing has no signed photo to get later.
        assert by_id[low]["photo_count"] == 0
        assert len(by_id[c["lids"][0]]["photos"]) == 60 and len(by_id[c["lids"][2]]["photos"]) == 60
        res = agent.ok(agent_review.get_listing_photos, claim_token=c["token"], listing_id=low)
        assert res["photos"] == [] and res["filter"]["reason"] == "below_min_sqft"
        # A filter value that is not valid gives no photo URL at all.
        su.execute(
            "UPDATE ops.setting SET value = '{\"min_sqft\": \"big\"}' WHERE key = 'listings.detail_filter'"
        )
        m = get_manifest(client, c["url"])
        assert all(x["photos"] == [] for x in m["listings"])
    finally:
        su.execute("UPDATE core.listing SET sqft = 3000 WHERE id = %s", (low,))


def test_no_photo_url_for_path_p_c_and_with_no_key(client: TestClient, agent: Agent, su) -> None:  # noqa: F811
    c = candidate_claim(agent, su, main=2)
    su.execute(
        "INSERT INTO ops.setting (key, value, updated_by) VALUES ('agents.photo_path', '\"P-C\"', 't')"
    )
    m = get_manifest(client, c["url"])
    assert m["photo_path"] == "P-C" and all(x["photos"] == [] for x in m["listings"])
    su.execute("DELETE FROM ops.setting WHERE key = 'agents.photo_path'")
    client.app.state.img_proxy = photos.ProxyConfig(key=None)  # type: ignore[attr-defined]
    m = get_manifest(client, c["url"])
    assert m["photo_path"] == "P-A" and all(x["photos"] == [] for x in m["listings"])


def test_get_listing_photos_gives_agent_urls(agent: Agent, su) -> None:  # noqa: F811
    lids = listing_ids(su)
    job = favorite_job(su, lids[3])
    token = agent.ok(agent_jobs.start_agent_job, job_id=job, task="favorite")["claim_token"]
    res = agent.ok(agent_review.get_listing_photos, claim_token=token, listing_id=lids[3], seqs=[0, 1])
    assert len(res["photos"]) == 2
    for p in res["photos"]:
        parts = urlsplit(p["url"])
        query = parse_qs(parts.query)
        assert query["a"] == ["1"]
        path = parts.path.removeprefix("/r/m")
        assert query["s"] == [photos.url_signature(KEY, "agent", "m", path, int(query["e"][0]))]


def test_hidden_listing_leaves_the_manifest(client: TestClient, agent: Agent, su) -> None:  # noqa: F811
    c = candidate_claim(agent, su, main=3)
    su.execute(
        "UPDATE core.listing SET hidden_at = now(), hidden_by = 'user:1' WHERE id = %s", (c["lids"][0],)
    )
    try:
        m = get_manifest(client, c["url"])
        assert [x["listing_id"] for x in m["listings"]] == c["lids"][1:3]
    finally:
        su.execute(
            "UPDATE core.listing SET hidden_at = NULL, hidden_by = NULL WHERE id = %s", (c["lids"][0],)
        )


# Keep rule: screen without keep, candidate with keep -----------------------------------------------------


def _ui_purposes(agent: Agent, lid: int) -> tuple[str | None, set[str]]:  # noqa: F811
    """Return the keep reason and the purposes of the photo URLs that the UI gets for a listing."""

    async def main() -> dict[str, Any]:
        async with await psycopg.AsyncConnection.connect(agent.info) as conn:
            config = photos.load_proxy_config({"SCOUT_IMG_PROXY_KEY": KEY_TEXT})
            answer = await photos.listing_photos(conn, lid, config, datetime.now(UTC))
            assert answer is not None
            return answer

    answer = asyncio.run(main())
    found: set[str] = set()
    for p in answer["photos"]:
        for size, url in (("m", p["medium"]), ("l", p["large"])):
            parts = urlsplit(url)
            query = parse_qs(parts.query)
            path = parts.path.removeprefix(f"/r/{size}")
            found |= {
                purpose
                for purpose in ("view", "keep", "agent")
                if query["s"] == [photos.url_signature(KEY, purpose, size, path, int(query["e"][0]))]
            }
    return answer["keep"], found


def test_only_a_candidate_gets_keep_urls(client: TestClient, agent: Agent, su) -> None:  # noqa: F811
    crit = criteria(su)
    # The photo filter set of the owner (photos.keep) keeps listings with no candidate row.
    # The test turns it off, so that only the favorite rule and the candidate rule apply.
    saved = su.execute("SELECT value FROM ops.setting WHERE key = 'photos.keep'").fetchone()
    su.execute("DELETE FROM ops.setting WHERE key = 'photos.keep'")
    try:
        _candidate_keep_flow(client, agent, su, crit)
    finally:
        if saved is not None:
            su.execute(
                "INSERT INTO ops.setting (key, value, updated_by) VALUES ('photos.keep', %s, 'test')",
                (json.dumps(saved[0]),),
            )


def _candidate_keep_flow(client: TestClient, agent: Agent, su, crit: dict[str, int]) -> None:  # noqa: F811
    c = candidate_claim(agent, su, main=2)
    match, weak = c["lids"][0], c["lids"][1]
    item_of = {i["listing_id"]: i["item_id"] for i in c["items"]}
    get_manifest(client, c["url"])
    # The screen pass: one listing has a yes on the must criterion, one listing has a no.
    res = agent.ok(
        agent_screen.submit_screen_results,
        claim_token=c["token"],
        run_id=c["run_id"],
        results=[
            screen_result(
                item_of[match],
                match,
                [finding(crit["big_windows"], match), finding(crit["mountain_view"], match)],
            ),
            screen_result(
                item_of[weak],
                weak,
                [
                    finding(crit["big_windows"], weak, verdict="no"),
                    finding(crit["mountain_view"], weak, verdict="no"),
                ],
            ),
        ],
    )
    assert [v["listing_id"] for v in res["verify"]] == [match]
    # After the screen and before the verify step: no candidate row and no keep URL for each listing.
    assert su.execute("SELECT count(*) FROM core.candidate").fetchone()[0] == 0
    for lid in (match, weak):
        assert _ui_purposes(agent, lid) == (None, {"view"})
    # The manifest never has a keep URL (checked by check_agent_url in the tests above).
    agent.ok(
        agent_screen.submit_verified_findings,
        claim_token=c["token"],
        run_id=c["run_id"],
        results=[
            {
                "listing_id": match,
                "findings": [
                    finding(crit["big_windows"], match, stage="verify"),
                    finding(crit["mountain_view"], match, stage="verify"),
                ],
            }
        ],
    )
    rows = su.execute("SELECT listing_id FROM core.candidate").fetchall()
    assert rows == [(match,)]
    # The candidate then gets keep URLs. The screened listing with no candidate row gets view URLs only.
    assert _ui_purposes(agent, match) == ("candidate", {"keep"})
    assert _ui_purposes(agent, weak) == (None, {"view"})
    # A later manifest download still has agent URLs only, also for the candidate.
    m = get_manifest(client, c["url"])
    for x in m["listings"]:
        for p in x["photos"]:
            assert p["medium_url"].endswith("&a=1") and p["large_url"].endswith("&a=1")
