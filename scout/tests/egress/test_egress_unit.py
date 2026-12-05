"""Unit tests of the egress checks that need no database (work package L3, check E-1 part 1).

No test sends a network request. No test opens a portal.
"""

from __future__ import annotations

import socket

import httpx
import pytest

from scout.egress import http as egress_http
from scout.egress.allowlist import EgressDenied
from scout.egress.budget import BudgetExceeded
from scout.egress.deny import (
    DENIED_DOMAINS,
    EGRESS_DENIED_DOMAINS,
    is_egress_denied_host,
    portal_hosts_in_text,
)
from scout.egress.http import (
    EgressHttpClient,
    ProviderRule,
    RawResult,
    _Refusal,
    check_rule,
    check_run,
    check_url,
    is_free_request,
    path_allowed,
    path_is_clean,
)
from scout.egress.sdk import MAX_SDK_TIMEOUT_S, SyncEgress, async_transport, requests_session, sdk_timeout

# The 8 domains of subsystem-listings.md section 6.4.
DESIGN_DOMAINS = (
    "redfin.com",
    "zillow.com",
    "realtor.com",
    "homes.com",
    "trulia.com",
    "cdn-redfin.com",
    "rdcpix.com",
    "zillowstatic.com",
)


def rule(**values: object) -> ProviderRule:
    base: dict[str, object] = {
        "key": "l3-unit",
        "enabled": True,
        "egress_class": "open_data",
        "hosts": ("neutral.l3.invalid",),
        "path_prefixes": (),
        "min_gap_ms": 0,
        "paused_until": None,
        "pause_reason": None,
        "paused": False,
    }
    base.update(values)
    return ProviderRule(**base)  # type: ignore[arg-type]


def test_design_domains_are_in_the_code_list() -> None:
    assert set(DESIGN_DOMAINS) <= DENIED_DOMAINS
    assert DENIED_DOMAINS <= EGRESS_DENIED_DOMAINS


@pytest.mark.parametrize("domain", DESIGN_DOMAINS)
def test_each_denied_domain_and_subdomain(domain: str) -> None:
    for host in (domain, f"www.{domain}", f"a.b.{domain}", domain.upper(), f"{domain}.", f"{domain}:443"):
        assert is_egress_denied_host(host), host


@pytest.mark.parametrize(
    "host",
    [
        "redfin.realtyapi.io",
        "realtor.realtyapi.io",
        "notredfin.com",
        "redfin.com.l3.invalid",
        "img.scoutguide.net",
        "neutral.l3.invalid",
    ],
)
def test_lookalike_hosts_are_not_denied(host: str) -> None:
    assert not is_egress_denied_host(host)


def test_permit_portal_is_denied_for_egress_only() -> None:
    assert is_egress_denied_host("aca-prod.accela.com")
    assert "accela.com" not in DENIED_DOMAINS


@pytest.mark.parametrize(
    "url",
    [
        "https://www.redfin.com/UT/Salt-Lake-City/home/1",
        "http://zillow.com/",
        "https://photos.zillowstatic.com/fp/x.jpg",
        "https://ssl.cdn-redfin.com/photo/48/x.jpg",
        "https://ap.rdcpix.com/x.jpg",
        "https://user:pw@www.realtor.com/",
        "https://www.trulia.com:8443/",
        "https://WWW.HOMES.COM./",
    ],
)
def test_check_url_denies_portals_first(url: str) -> None:
    with pytest.raises(_Refusal) as info:
        check_url(httpx.URL(url), container="worker")
    assert info.value.outcome == "denied"
    assert "deny list" in str(info.value)
    assert isinstance(info.value.error, EgressDenied)


@pytest.mark.parametrize(
    ("url", "text"),
    [
        ("http://neutral.l3.invalid/", "https"),
        ("https://u:p@neutral.l3.invalid/", "user name"),
        ("https://neutral.l3.invalid:8443/", "port"),
        ("https://192.0.2.10/", "IP address"),
        ("https://[2001:db8::1]/", "IP address"),
    ],
)
def test_check_url_refuses_unsafe_forms(url: str, text: str) -> None:
    with pytest.raises(_Refusal) as info:
        check_url(httpx.URL(url), container="worker")
    assert text in str(info.value)


def test_app_container_has_an_empty_allowlist() -> None:
    with pytest.raises(_Refusal, match="empty allowlist"):
        check_url(httpx.URL("https://neutral.l3.invalid/"), container="app")
    assert check_url(httpx.URL("https://Neutral.L3.invalid./x"), container="worker") == "neutral.l3.invalid"


def test_host_must_be_an_exact_allowlist_name() -> None:
    check_rule(rule(), httpx.URL("https://neutral.l3.invalid/a"), "neutral.l3.invalid")
    for host in ("other.l3.invalid", "x.neutral.l3.invalid", "l3.invalid"):
        with pytest.raises(_Refusal, match="not in the allowlist"):
            check_rule(rule(), httpx.URL(f"https://{host}/a"), host)


@pytest.mark.parametrize(
    "path",
    ["/a/../b", "/a/./b", "/..", "/a/%2e%2e/b", "/a%2Fb", "/a%5cb", "/a\\b", "relative"],
)
def test_unclean_paths(path: str) -> None:
    assert not path_is_clean(path)


def test_path_prefixes() -> None:
    arcgis = ("/99lidPhWCzftIe9K/", "/WHM6qC35aMtyAAlN/")
    host = "services1.l3.invalid"
    assert path_allowed(arcgis, host, "/99lidPhWCzftIe9K/arcgis/rest/services/x/query")
    assert path_allowed(arcgis, host, "/WHM6qC35aMtyAAlN/arcgis/rest/services/y")
    assert not path_allowed(arcgis, host, "/otherOrg/arcgis/rest/services/x")
    assert not path_allowed(arcgis, host, "/99lidphwczftie9k/x")  # The prefix is case sensitive.
    assert not path_allowed(arcgis, host, "/99lidPhWCzftIe9K")  # No partial segment.
    assert not path_allowed(arcgis, host, "/99lidPhWCzftIe9K/../otherOrg/x")
    assert path_allowed((), host, "/any/path")
    assert not path_allowed((), host, "/any/../path")


def test_host_qualified_path_prefixes() -> None:
    push = ("web.push.apple.com/", "fcm.googleapis.com/fcm/send/", "updates.push.services.mozilla.com/wpush/")
    assert path_allowed(push, "web.push.apple.com", "/QGuQyavXutnMH")
    assert path_allowed(push, "fcm.googleapis.com", "/fcm/send/abc:def")
    assert not path_allowed(push, "fcm.googleapis.com", "/v1/projects/x/messages:send")
    assert path_allowed(push, "updates.push.services.mozilla.com", "/wpush/v2/gAAAA")
    assert not path_allowed(push, "updates.push.services.mozilla.com", "/other")
    # A host with no entry in a non-empty list is refused.
    assert not path_allowed(push, "neutral.l3.invalid", "/")


def test_photo_class_needs_a_signed_url() -> None:
    photo = rule(
        egress_class="photo", hosts=("img.scoutguide.net",), path_prefixes=("/r/m/photo/", "/r/l/photo/")
    )
    host = "img.scoutguide.net"
    check_rule(photo, httpx.URL(f"https://{host}/r/m/photo/48/a/1.jpg?e=1767312000&s=abc&k=1"), host)
    for url in (
        f"https://{host}/r/m/photo/48/a/1.jpg",
        f"https://{host}/r/m/photo/48/a/1.jpg?e=1767312000",
        f"https://{host}/r/m/photo/48/a/1.jpg?e=1&s=",
    ):
        with pytest.raises(_Refusal, match="signed photo URLs"):
            check_rule(photo, httpx.URL(url), host)
    with pytest.raises(_Refusal, match="path-prefix"):
        check_rule(photo, httpx.URL(f"https://{host}/admin/status?e=1&s=x"), host)


def test_portal_url_in_query_is_refused_except_unblocker() -> None:
    url = httpx.URL("https://neutral.l3.invalid/fetch", params={"url": "https://www.redfin.com/UT/x"})
    with pytest.raises(_Refusal, match="portal host"):
        check_rule(rule(), url, "neutral.l3.invalid")
    double = httpx.URL("https://neutral.l3.invalid/fetch?u=https%253A%252F%252Fwww.zillow.com%252F")
    with pytest.raises(_Refusal, match="portal host"):
        check_rule(rule(), double, "neutral.l3.invalid")
    check_rule(rule(egress_class="unblocker_api"), url, "neutral.l3.invalid")
    assert portal_hosts_in_text("q=redfin.realtyapi.io&x=homes.comfort.invalid") == set()


def test_unknown_class_is_refused() -> None:
    with pytest.raises(_Refusal, match="unknown egress class"):
        check_rule(rule(egress_class="other"), httpx.URL("https://neutral.l3.invalid/"), "neutral.l3.invalid")


async def test_client_refuses_before_dns_with_no_database(monkeypatch: pytest.MonkeyPatch) -> None:
    """A denied URL fails in check_url. The client opens no pool connection and no socket."""

    def no_dns(*args: object, **kwargs: object) -> object:
        raise AssertionError("The egress client made a DNS query for a denied host.")

    monkeypatch.setattr(socket, "getaddrinfo", no_dns)
    writes: list[dict[str, object]] = []

    async def fake_refusal(pool: object, **kwargs: object) -> None:
        writes.append(kwargs)

    monkeypatch.setattr(egress_http, "_write_refusal", fake_refusal)

    class NoPool:
        def connection(self) -> object:
            raise AssertionError("A denied URL must not reach the database step.")

    client = EgressHttpClient(NoPool())  # type: ignore[arg-type]
    try:
        for domain in DESIGN_DOMAINS:
            with pytest.raises(EgressDenied):
                await client.get(f"https://www.{domain}/x?apikey=k", provider_key="l3-unit")
    finally:
        await client.aclose()
    assert [w["host"] for w in writes] == [f"www.{d}" for d in DESIGN_DOMAINS]
    assert {w["outcome"] for w in writes} == {"denied"}


def test_relay_only_class_needs_a_relay_route() -> None:
    # Review fix: the class relay_only refuses a request that has no relay route.
    relay_only = rule(egress_class="relay_only")
    url = httpx.URL("https://neutral.l3.invalid/a")
    with pytest.raises(_Refusal, match="relay_only") as info:
        check_rule(relay_only, url, "neutral.l3.invalid")
    assert info.value.outcome == "denied"
    assert isinstance(info.value.error, EgressDenied)
    with pytest.raises(_Refusal, match="relay_only"):
        check_rule(relay_only, url, "neutral.l3.invalid", relayed=False)
    check_rule(relay_only, url, "neutral.l3.invalid", relayed=True)
    # Each other class does not need the relay.
    check_rule(rule(), url, "neutral.l3.invalid", relayed=False)


def test_method_and_container_values() -> None:
    with pytest.raises(ValueError, match="container"):
        EgressHttpClient(None, container="other")  # type: ignore[arg-type]


# ---------------------------------------------------------------- money guard (check 11)


def test_paid_provider_needs_a_run_id() -> None:
    search = httpx.URL("https://redfin.realtyapi.io/search/bylocation?location=x")
    with pytest.raises(_Refusal) as caught:
        check_run("realtyapi-redfin", True, search, "GET", None)
    assert caught.value.outcome == "budget"
    assert isinstance(caught.value.error, BudgetExceeded) and caught.value.error.limit == "no_run"
    check_run("realtyapi-redfin", True, search, "GET", 7)
    # A provider with no billing settings sends with no run id.
    check_run("l3-unit", False, httpx.URL("https://neutral.l3.invalid/x"), "GET", None)


def test_only_the_exact_openapi_file_is_free() -> None:
    free = httpx.URL("https://redfin.realtyapi.io/openapi.json")
    assert is_free_request("GET", free, "realtyapi-redfin")
    check_run("realtyapi-redfin", True, free, "GET", None)
    for method, url, key in (
        ("POST", "https://redfin.realtyapi.io/openapi.json", "realtyapi-redfin"),
        ("GET", "https://redfin.realtyapi.io/openapi.json?x=1", "realtyapi-redfin"),
        ("GET", "https://redfin.realtyapi.io/openapi.json/", "realtyapi-redfin"),
        ("GET", "https://redfin.realtyapi.io:8443/openapi.json", "realtyapi-redfin"),
        ("GET", "https://realtor.realtyapi.io/openapi.json", "realtyapi-redfin"),
        ("GET", "https://redfin.realtyapi.io/openapi.json", "realtyapi-realtor"),
    ):
        assert not is_free_request(method, httpx.URL(url), key), (method, url, key)
        with pytest.raises(_Refusal):
            check_run(key, True, httpx.URL(url), method, None)


# ---------------------------------------------------------------- SDK timeouts


def test_sdk_timeout_values() -> None:
    assert sdk_timeout(45) == 45.0
    assert sdk_timeout({"connect": 5.0, "read": 45.0, "write": 5.0, "pool": 5.0}) == 45.0
    assert sdk_timeout((3.05, 27)) == 27.0
    assert sdk_timeout(None) is None
    assert sdk_timeout({"connect": None, "read": None}) is None
    assert sdk_timeout(True) is None
    assert sdk_timeout(0) is None
    assert sdk_timeout(10**6) == MAX_SDK_TIMEOUT_S


class _Recorder:
    """A fake ExchangeClient. It records the timeout of each exchange and returns HTTP 200."""

    def __init__(self) -> None:
        self.timeouts: list[float | None] = []

    async def exchange(self, method: str, url: str, **kwargs: object) -> RawResult:
        self.timeouts.append(kwargs.get("timeout_s"))  # type: ignore[arg-type]
        return RawResult(200, [("content-type", "application/json")], b"{}", "HTTP/1.1")


async def test_async_transport_passes_the_sdk_timeout() -> None:
    recorder = _Recorder()
    transport = async_transport(recorder, provider_key="l3-unit")  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=transport, timeout=45.0) as client:
        await client.get("https://neutral.l3.invalid/a")
        await client.get("https://neutral.l3.invalid/b", timeout=httpx.Timeout(5.0, read=600.0))
    assert recorder.timeouts == [45.0, 600.0]


async def test_anthropic_sdk_timeout_reaches_the_egress_client(monkeypatch: pytest.MonkeyPatch) -> None:
    import anthropic
    import httpx2

    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)

    class MessageRecorder(_Recorder):
        async def exchange(self, method: str, url: str, **kwargs: object) -> RawResult:
            self.timeouts.append(kwargs.get("timeout_s"))  # type: ignore[arg-type]
            body = (
                b'{"id":"msg_l3","type":"message","role":"assistant","model":"claude-l3-test",'
                b'"content":[{"type":"text","text":"pong"}],"stop_reason":"end_turn","stop_sequence":null,'
                b'"usage":{"input_tokens":3,"output_tokens":1}}'
            )
            return RawResult(200, [("content-type", "application/json")], body, "HTTP/1.1")

    recorder = MessageRecorder()
    transport = async_transport(recorder, provider_key="l3-unit", module=httpx2)  # type: ignore[arg-type]
    sdk = anthropic.AsyncAnthropic(
        api_key="fake-key-l3-unit",
        base_url="https://api.l3.invalid",
        max_retries=0,
        timeout=45.0,
        http_client=httpx2.AsyncClient(transport=transport),
    )
    try:
        await sdk.messages.create(
            model="claude-l3-test", max_tokens=5, messages=[{"role": "user", "content": "x"}]
        )
    finally:
        await sdk.close()
    assert recorder.timeouts == [45.0]


async def test_requests_adapter_passes_the_timeout_tuple() -> None:
    import asyncio

    recorder = _Recorder()
    session = requests_session(SyncEgress(recorder), provider_key="l3-unit")  # type: ignore[arg-type]
    await asyncio.to_thread(session.get, "https://neutral.l3.invalid/x", timeout=(3.05, 27))
    await asyncio.to_thread(session.get, "https://neutral.l3.invalid/y")
    assert recorder.timeouts == [27.0, None]
