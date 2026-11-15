"""Unit tests of the R2 store of the mail ingest (work package M3). No test opens a connection."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials

from scout.egress.allowlist import EgressDenied
from scout.mail.r2 import (
    EMPTY_SHA256,
    KEY_RE,
    R2AuthFailed,
    R2ConfigError,
    R2Error,
    R2Store,
    R2Unavailable,
    canonical_query,
    r2_host,
    sign_request,
)
from tests.mail.ingest_fakes import ACCOUNT_ID, BUCKET, HOST, FakeR2, Resp, make_key

ACCESS = "testaccesskeyid0123456789abcdef"
SECRET = "test-secret-not-real-0123456789abcdef0123456789abcdef"  # noqa: S105
NOW = datetime(2026, 11, 14, 18, 30, 5, tzinfo=UTC)
CONTRACT = json.loads(
    (Path(__file__).resolve().parents[2] / "contracts" / "mail-edge-object.json").read_text(encoding="utf-8")
)


def store(egress: Any) -> R2Store:
    return R2Store(
        egress,
        account_id=ACCOUNT_ID,
        bucket=BUCKET,
        access_key_id=ACCESS,
        secret_access_key=SECRET,
        now=lambda: NOW,
    )


@pytest.mark.parametrize(
    ("method", "path", "params"),
    [
        ("GET", f"/{BUCKET}", {"list-type": "2", "prefix": "inbound/", "max-keys": "1000"}),
        ("GET", f"/{BUCKET}", {"list-type": "2", "prefix": "inbound/", "continuation-token": "1a+/b=c d~e"}),
        ("GET", f"/{BUCKET}/{make_key(7)}", {}),
        ("DELETE", f"/{BUCKET}/{make_key(7)}", {}),
    ],
)
def test_signature_equals_the_botocore_signature(method: str, path: str, params: dict[str, str]) -> None:
    ours = sign_request(
        method=method,
        host=HOST,
        path=path,
        params=params,
        access_key_id=ACCESS,
        secret_access_key=SECRET,
        now=NOW,
    )
    query = canonical_query(params)
    url = f"https://{HOST}{path}" + (f"?{query}" if query else "")
    request = AWSRequest(method=method, url=url, headers={"x-amz-content-sha256": EMPTY_SHA256})
    signer = SigV4Auth(Credentials(ACCESS, SECRET), "s3", "auto")

    import botocore.auth as auth_module

    old = auth_module.get_current_datetime
    auth_module.get_current_datetime = lambda *args, **kwargs: NOW.replace(tzinfo=None)  # type: ignore[assignment]
    try:
        signer.add_auth(request)
    finally:
        auth_module.get_current_datetime = old
    assert request.headers["X-Amz-Date"] == ours["x-amz-date"]
    assert request.headers["Authorization"] == ours["Authorization"]
    # The URL that httpx sends must keep the canonical query string.
    sent = httpx.Request(method, url)
    assert sent.url.raw_path.decode() == path + (f"?{query}" if query else "")


def test_key_form_equals_the_contract() -> None:
    assert KEY_RE.pattern == CONTRACT["key"]["regex"]
    assert KEY_RE.fullmatch(CONTRACT["key"]["example"])
    assert CONTRACT["bucket"] == BUCKET


def test_metadata_decoding_follows_the_contract_vectors() -> None:
    fake = FakeR2()
    for n, vector in enumerate(CONTRACT["vectors"]):
        key = make_key(n)
        fake.objects[key] = (
            b"x",
            {"mail-from": vector["encoded"], "rcpt-to": vector["encoded"], "raw-size": "1"},
        )
        got = asyncio.run(store(fake).get(key))
        assert got is not None
        assert got.metadata["mail-from"] == vector["value"]
        assert got.metadata["rcpt-to"] == vector["value"]


def test_list_reads_each_page() -> None:
    fake = FakeR2(page_size=1000)
    for n in range(2300):
        fake.put(make_key(n), b"m", rcpt_to="owner@scoutguide.net")
    items = asyncio.run(store(fake).list_objects())
    assert len(items) == 2300 and fake.list_pages == 3
    assert [i.key for i in items] == sorted(fake.objects)
    assert all(i.size == 1 for i in items)


def test_get_and_delete() -> None:
    fake = FakeR2()
    key = make_key(1)
    fake.put(key, b"raw \xff bytes", mail_from="<>", rcpt_to="Owner+Tag@scoutguide.net")
    s = store(fake)
    got = asyncio.run(s.get(key))
    assert got is not None and got.data == b"raw \xff bytes"
    assert got.metadata["mail-from"] == "<>" and got.metadata["rcpt-to"] == "Owner+Tag@scoutguide.net"
    assert "xff" not in repr(got) and "bytes" not in repr(got)
    asyncio.run(s.delete(key))
    assert asyncio.run(s.get(key)) is None
    asyncio.run(s.delete(key))  # A missing object is not an error.


def test_wrong_length_is_refused() -> None:
    class Short(FakeR2):
        async def request(self, method: str, url: str, **kwargs: Any) -> Resp:
            resp = await super().request(method, url, **kwargs)
            if method == "GET" and resp.content and b"<" not in resp.content[:1]:
                resp.content = resp.content[:-1]
            return resp

    fake = Short()
    fake.put(make_key(1), b"0123456789", rcpt_to="owner@scoutguide.net")
    with pytest.raises(R2Unavailable):
        asyncio.run(store(fake).get(make_key(1)))


def test_errors() -> None:
    fake = FakeR2()
    fake.status = 403
    with pytest.raises(R2AuthFailed):
        asyncio.run(store(fake).list_objects())
    fake.status = 503
    with pytest.raises(R2Unavailable):
        asyncio.run(store(fake).list_objects())
    fake.status = None
    fake.down = True
    with pytest.raises(R2Unavailable):
        asyncio.run(store(fake).list_objects())

    class Denied:
        async def request(self, *a: Any, **k: Any) -> Any:
            raise EgressDenied("The host is not in the allowlist.")

    with pytest.raises(R2Unavailable) as info:
        asyncio.run(store(Denied()).list_objects())
    assert SECRET not in str(info.value) and ACCESS not in str(info.value)


def test_key_outside_the_contract_is_refused_before_a_request() -> None:
    fake = FakeR2()
    for bad in ("inbound/../x", "other/key.eml", "inbound/x.eml?y=1"):
        with pytest.raises(R2Error):
            asyncio.run(store(fake).get(bad))
        with pytest.raises(R2Error):
            asyncio.run(store(fake).delete(bad))
    assert fake.calls == []


def test_settings_are_checked() -> None:
    with pytest.raises(R2ConfigError):
        r2_host("not-an-account")
    with pytest.raises(R2ConfigError):
        R2Store(
            FakeR2(),
            account_id=ACCOUNT_ID,
            bucket="Bad_Bucket",
            access_key_id=ACCESS,
            secret_access_key=SECRET,
        )
    with pytest.raises(R2ConfigError):
        R2Store(FakeR2(), account_id=ACCOUNT_ID, bucket=BUCKET, access_key_id=ACCESS, secret_access_key="a b")
    assert SECRET not in repr(store(FakeR2()))


def test_list_answer_with_a_document_type_is_refused() -> None:
    class Evil(FakeR2):
        def _list(self, query: dict[str, list[str]]) -> Resp:
            return Resp(200, {}, b'<!DOCTYPE x [<!ENTITY a "b">]><ListBucketResult>&a;</ListBucketResult>')

    with pytest.raises(R2Unavailable):
        asyncio.run(store(Evil()).list_objects())
