"""M6 tests against a real database: HTML view, image consent, attachment links and the content origin.

The mail server is the fake of tests/mail/fake_m6.py. Covered checks of subsystem-mail.md row M6:
- With images blocked, no response holds a remote image address. After "Show images", each image address
  is a signed URL of the image proxy.
- content.scoutguide.net/ and each non-/content/* path give 404. The session cookie name starts with __Host-.
- HTML and SVG attachments download and never render on the app origin. An attachment name with CR, LF and
  quotes gives a correct filename* header.
- An 18 MiB attachment downloads with an equal SHA-256.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import time
from collections.abc import Iterator
from urllib.parse import parse_qs, unquote, urlsplit

import psycopg
import pytest
from fastapi.testclient import TestClient

from scout.api import content, photos
from scout.api.app import create_app
from scout.api.config import Settings
from scout.auth.crypto import SecretBox
from scout.auth.sessions import SESSION_COOKIE
from scout.egress.mail_jmap import JmapTransport
from scout.mail.cli import SlotKeys, store
from scout.mail.jmap import JmapClient
from scout.mail.service import MailService
from scout.mail.view import AttachmentRef
from scout.web.security import CONTENT_HEADERS
from tests.app.conftest import ORIGIN, ROLE_PASSWORD, make_user
from tests.app.test_app_db import _csrf, _enroll
from tests.mail.fake_jmap import API_URL
from tests.mail.fake_m6 import NESTED_200K, NEWSLETTER, FakeJmapM6, hostile_files

KEYS = {
    "owner": "API_m6-db-owner-0123456789abcdef",
    "wife": "API_m6-db-wife-0123456789abcdef",
    "alerts": "API_m6-db-alerts-0123456789abcdef",
    "scout": "API_m6-db-scout-0123456789abcdef",
}
PROXY_KEY = bytes(range(32))
CONTENT = "https://content.scoutguide.net"
BIG = os.urandom(1024) * (18 * 1024)


@pytest.fixture(scope="module")
def world(db_settings: Settings, database: dict) -> Iterator[dict]:
    fake = FakeJmapM6()
    for slot, key in KEYS.items():
        fake.add_account(f"acc{slot}", f"{slot}@scoutguide.net", key)
    ids = {p.stem[:2]: fake.add_eml("accowner", p.read_bytes())["id"] for p in hostile_files()}
    ids["news"] = fake.add_eml("accowner", NEWSLETTER.read_bytes())["id"]
    ids["junk"] = fake.add_eml("accowner", NEWSLETTER.read_bytes(), role="junk")["id"]
    ids["alert"] = fake.add_eml("accalerts", NEWSLETTER.read_bytes())["id"]
    # The same From address, but the edge header has no DMARC pass (a forged sender).
    ids["forged"] = fake.add_eml("accowner", NEWSLETTER.read_bytes().replace(b"dmarc=pass", b"dmarc=fail"))[
        "id"
    ]
    ids["no-edge"] = fake.add_eml(
        "accowner", re.sub(rb"(?m)^X-Scout-Edge:.*\r?\n", b"", NEWSLETTER.read_bytes())
    )["id"]
    ids["nested"] = fake.add_eml("accowner", NESTED_200K.read_bytes())["id"]
    big = fake.add_email("accowner", "Big file", "See the file.")
    big["attachments"] = [
        {
            "partId": "9",
            "blobId": fake.add_blob("accowner", BIG, "application/zip"),
            "size": len(BIG),
            "name": "big.zip",
            "type": "application/zip",
            "disposition": "attachment",
            "cid": None,
        }
    ]
    ids["big"] = big["id"]
    with psycopg.connect(database["dsn"], autocommit=True) as su:
        owner, wife = make_user(su, "admin"), make_user(su, "member")
        uid = {
            u: su.execute("SELECT id FROM auth.app_user WHERE username = %s", (u,)).fetchone()[0]
            for u in (owner, wife)
        }
    app_dsn = psycopg.conninfo.make_conninfo(database["dsn"], user="scout_app", password=ROLE_PASSWORD)
    slots = {
        s: SlotKeys(slot=s, account_id=f"acc{s}", key=k, address=f"{s}@scoutguide.net")
        for s, k in KEYS.items()
    }
    with psycopg.connect(app_dsn) as conn:
        store(conn, SecretBox(db_settings.secret_store_key), slots, {"owner": uid[owner], "wife": uid[wife]})
    service = MailService(JmapClient(JmapTransport(API_URL, transport=fake.transport())))
    app = create_app(db_settings)
    app.state.mail_service = service
    app.state.img_proxy = photos.ProxyConfig(key=PROXY_KEY, origin=photos.DEFAULT_PROXY_ORIGIN)
    clients = {}
    for name, username in (("owner", owner), ("wife", wife)):
        c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
        c.__enter__()
        _enroll(c, username)
        clients[name] = c
    anon = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    anon.__enter__()
    blob = TestClient(app, base_url=CONTENT)
    blob.__enter__()
    try:
        yield {
            "fake": fake,
            "c": clients,
            "anon": anon,
            "blob": blob,
            "ids": ids,
            "app": app,
            "dsn": database["dsn"],
            "uid": uid[owner],
            "settings": db_settings,
        }
    finally:
        for c in [*clients.values(), anon, blob]:
            c.__exit__(None, None, None)


def _parts(world: dict, key: str) -> list[dict]:
    return world["fake"].accounts["accowner"].emails[world["ids"][key]]["attachments"]


def _link(world: dict, key: str, part: str, inline: bool = False, who: str = "owner"):
    c = world["c"][who]
    return c.post(
        f"/api/mail/messages/{world['ids'][key]}/attachments/{part}/link",
        json={"inline": inline},
        headers=_csrf(c),
    )


def _path(url: str) -> str:
    assert url.startswith(CONTENT + "/content/")
    return url.removeprefix(CONTENT)


def test_routes_need_a_session_and_a_csrf_token(world: dict) -> None:
    e = world["ids"]["news"]
    anon, owner = world["anon"], world["c"]["owner"]
    assert anon.get(f"/api/mail/messages/{e}/html").status_code == 401
    assert anon.post(f"/api/mail/messages/{e}/images/always", json={"allow": True}).status_code == 401
    assert anon.post(f"/api/mail/messages/{e}/attachments/p1/link", json={}).status_code == 401
    assert owner.post(f"/api/mail/messages/{e}/images/always", json={"allow": True}).status_code == 403
    assert owner.post(f"/api/mail/messages/{e}/attachments/p1/link", json={}).status_code == 403
    assert SESSION_COOKIE.startswith("__Host-")
    assert any(name.startswith("__Host-") for name in owner.cookies)
    assert all(name.startswith("__Host-") for name in owner.cookies)


def test_images_are_blocked_by_default(world: dict) -> None:
    r = world["c"]["owner"].get(f"/api/mail/messages/{world['ids']['news']}/html")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["images"] == {
        "shown": False,
        "blocked": 1,
        "proxied": 0,
        "always": False,
        "can_show": True,
        "proxy_origin": None,
    }
    assert "news.example.org/img" not in r.text and "img.scoutguide.net" not in r.text
    assert "data:image/png;base64," in body["html"] and ".hero{" in body["css"]
    assert r.headers["cache-control"] == "no-store"


def test_show_images_gives_only_signed_proxy_urls(world: dict) -> None:
    r = world["c"]["owner"].get(f"/api/mail/messages/{world['ids']['news']}/html?images=1")
    body = r.json()
    assert body["images"]["shown"] and body["images"]["proxied"] == 1 and body["images"]["blocked"] == 0
    assert body["images"]["proxy_origin"] == "https://img.scoutguide.net"
    sources = re.findall(r'src="([^"]+)"', body["html"])
    remote = [s.replace("&amp;", "&") for s in sources if not s.startswith("data:")]
    assert len(remote) == 1 and "news.example.org/img" not in r.text
    parts = urlsplit(remote[0])
    assert parts.netloc == "img.scoutguide.net" and parts.path.startswith("/m/")
    query = parse_qs(parts.query)
    expiry = int(query["e"][0])
    assert time.time() + 3500 < expiry <= time.time() + 7300
    assert query["s"][0] == photos.url_signature(PROXY_KEY, "mail", "-", parts.path, expiry)
    encoded = parts.path.removeprefix("/m/")
    target = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode()
    assert target == "https://news.example.org/img/cafe.jpg"


def test_junk_message_and_missing_key_show_no_image(world: dict) -> None:
    c = world["c"]["owner"]
    body = c.get(f"/api/mail/messages/{world['ids']['junk']}/html?images=1").json()
    assert not body["images"]["shown"] and not body["images"]["can_show"]
    assert "img.scoutguide.net" not in body["html"]
    saved = world["app"].state.img_proxy
    world["app"].state.img_proxy = photos.ProxyConfig(key=None, origin=photos.DEFAULT_PROXY_ORIGIN)
    try:
        body = c.get(f"/api/mail/messages/{world['ids']['news']}/html?images=1").json()
        assert not body["images"]["shown"] and "img.scoutguide.net" not in body["html"]
    finally:
        world["app"].state.img_proxy = saved


def test_always_show_for_a_sender_is_for_one_user(world: dict) -> None:
    c, e = world["c"]["owner"], world["ids"]["news"]
    r = c.post(f"/api/mail/messages/{e}/images/always", json={"allow": True}, headers=_csrf(c))
    assert r.status_code == 200 and r.json() == {"sender": "news@news.example.org", "always": True}
    body = c.get(f"/api/mail/messages/{e}/html").json()
    assert body["images"]["shown"] and body["images"]["always"] and body["images"]["proxied"] == 1
    # The Junk copy of the same sender stays blocked. The other user is not changed.
    assert not c.get(f"/api/mail/messages/{world['ids']['junk']}/html").json()["images"]["shown"]
    wife = world["c"]["wife"].get(f"/api/mail/messages/{world['ids']['alert']}/html?account=alerts").json()
    assert not wife["images"]["shown"] and wife["images"]["blocked"] == 1
    with psycopg.connect(world["dsn"]) as su:
        rows = su.execute("SELECT user_id, sender FROM ops.mail_image_sender").fetchall()
    assert rows == [(world["uid"], "news@news.example.org")]
    r = c.post(f"/api/mail/messages/{e}/images/always", json={"allow": False}, headers=_csrf(c))
    assert r.json()["always"] is False
    assert not c.get(f"/api/mail/messages/{e}/html").json()["images"]["shown"]


def test_always_show_needs_a_dmarc_pass(world: dict) -> None:
    c, e = world["c"]["owner"], world["ids"]["news"]
    r = c.post(f"/api/mail/messages/{e}/images/always", json={"allow": True}, headers=_csrf(c))
    assert r.status_code == 200
    try:
        assert c.get(f"/api/mail/messages/{e}/html").json()["images"]["shown"]
        for key in ("forged", "no-edge"):
            r = c.get(f"/api/mail/messages/{world['ids'][key]}/html")
            body = r.json()
            # The sender is approved, but the message did not pass DMARC. Images stay blocked.
            assert body["images"] == {
                "shown": False,
                "blocked": 1,
                "proxied": 0,
                "always": False,
                "can_show": True,
                "proxy_origin": None,
            }
            assert "img.scoutguide.net" not in r.text and "news.example.org/img" not in r.text
            # The person can still ask for the images of this one message.
            body = c.get(f"/api/mail/messages/{world['ids'][key]}/html?images=1").json()
            assert body["images"]["shown"] and body["images"]["proxied"] == 1
            assert body["images"]["always"] is False
    finally:
        c.post(f"/api/mail/messages/{e}/images/always", json={"allow": False}, headers=_csrf(c))


def test_junk_message_has_no_active_link(world: dict) -> None:
    c = world["c"]["owner"]
    assert (
        'href="https://news.example.org/read?id=7"'
        in c.get(f"/api/mail/messages/{world['ids']['news']}/html").json()["html"]
    )
    for images in (0, 1):
        html = c.get(f"/api/mail/messages/{world['ids']['junk']}/html?images={images}").json()["html"]
        assert "href" not in html and "news.example.org/read" not in html


def test_200k_nested_elements_give_404_and_other_requests_get_answers(world: dict) -> None:
    c = world["c"]["owner"]
    start = time.perf_counter()
    r = c.get(f"/api/mail/messages/{world['ids']['nested']}/html")
    assert time.perf_counter() - start < 2.0
    assert r.status_code == 404 and r.json()["detail"] == "The message has no safe HTML part."
    assert c.get(f"/api/mail/messages/{world['ids']['news']}/html").status_code == 200


def test_other_user_gets_404(world: dict) -> None:
    wife = world["c"]["wife"]
    e = world["ids"]["news"]
    assert wife.get(f"/api/mail/messages/{e}/html").status_code == 404
    assert _link(world, "38", _parts(world, "38")[0]["partId"], who="wife").status_code == 404
    r = wife.post(f"/api/mail/messages/{e}/images/always", json={"allow": True}, headers=_csrf(wife))
    assert r.status_code == 404


def test_hostile_set_through_the_api(world: dict) -> None:
    c = world["c"]["owner"]
    for path in hostile_files():
        for images in (0, 1):
            r = c.get(f"/api/mail/messages/{world['ids'][path.stem[:2]]}/html?images={images}")
            assert r.status_code == 200, (path.stem, r.text)
            assert r.headers["content-type"] == "application/json"
            html = r.json()["html"].lower()
            assert "<script" not in html and "onerror" not in html.replace("&quot;", "") or "<" not in html
            assert "evil.example" not in re.sub(r'href="[^"]*"', "", html) or path.stem[:2] in ("32",)
            for key in KEYS.values():
                assert key not in r.text
    assert world["fake"].hosts == {"172.30.240.2"}


def test_html_and_svg_attachments_are_downloads_on_the_content_origin(world: dict) -> None:
    parts = _parts(world, "38")
    for part in parts[:2]:
        r = _link(world, "38", part["partId"], inline=True)
        assert r.status_code == 200, r.text
        assert r.json()["inline"] is False and r.json()["expires_in"] == 300
        path = _path(r.json()["url"])
        got = world["blob"].get(path)
        assert got.status_code == 200
        assert got.headers["content-type"] == "application/octet-stream"
        assert got.headers["content-disposition"].startswith("attachment;")
        assert got.headers["content-security-policy"] == CONTENT_HEADERS["Content-Security-Policy"]
        assert got.headers["content-security-policy"].startswith("sandbox;")
        assert got.headers["x-content-type-options"] == "nosniff"
        assert "set-cookie" not in got.headers
        assert got.content == world["fake"].accounts["accowner"].blobs[part["blobId"]][0]
        # The app origin never serves the attachment, with or without a session.
        assert world["c"]["owner"].get(path).status_code == 404
        assert world["anon"].get(path).status_code == 404


def test_hostile_file_name_gives_a_correct_header(world: dict) -> None:
    part = _parts(world, "38")[2]
    assert "\r\n" in part["name"] and '"' in part["name"]
    r = _link(world, "38", part["partId"], inline=True)
    assert r.json()["inline"] is True
    got = world["blob"].get(_path(r.json()["url"]))
    assert got.status_code == 200 and got.headers["content-type"] == "application/pdf"
    assert "set-cookie" not in got.headers
    value = got.headers["content-disposition"]
    m = re.fullmatch(
        r"inline; filename=\"([A-Za-z0-9 ._()\[\]-]+)\"; filename\*=UTF-8''([A-Za-z0-9%._~-]+)", value
    )
    assert m, value
    assert unquote(m.group(2)) == part["name"].replace("\r", "").replace("\n", "")
    download = world["blob"].get(_path(_link(world, "38", part["partId"]).json()["url"]))
    assert download.headers["content-type"] == "application/octet-stream"
    assert download.headers["content-disposition"].startswith("attachment;")


def test_content_disposition_unit() -> None:
    value = content.content_disposition('a"b\r\nSet-Cookie: x=1; é.pdf', False)
    assert "\r" not in value and "\n" not in value and value.count('"') == 2
    assert value.endswith("filename*=UTF-8''a%22bSet-Cookie%3A%20x%3D1%3B%20%C3%A9.pdf")
    assert (
        content.content_disposition("", True)
        == "inline; filename=\"attachment\"; filename*=UTF-8''attachment"
    )


def test_18_mib_attachment_has_an_equal_sha256(world: dict) -> None:
    assert len(BIG) == 18 * 1024 * 1024
    r = _link(world, "big", "9")
    got = world["blob"].get(_path(r.json()["url"]))
    assert got.status_code == 200
    assert hashlib.sha256(got.content).hexdigest() == hashlib.sha256(BIG).hexdigest()


def test_content_host_serves_only_content_paths(world: dict) -> None:
    blob = world["blob"]
    for path in ("/", "/index.html", "/healthz", "/api/auth/me", "/api/mail/mailboxes", "/content", "/mail",
                 "/content/", "/_app/version.json", "/Content/x", "//content/x"):  # fmt: skip
        r = blob.get(path)
        assert r.status_code == 404, path
        assert r.headers["content-security-policy"].startswith("sandbox;")
        assert "set-cookie" not in r.headers
    path = _path(_link(world, "38", _parts(world, "38")[0]["partId"]).json()["url"])
    assert blob.post(path).status_code == 404
    assert blob.post("/api/auth/login", json={"username": "a", "password": "b"}).status_code == 404
    # The session cookie of the app does not open an app route on the content host.
    cookies = dict(world["c"]["owner"].cookies)
    r = blob.get("/api/auth/me", headers={"Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items())})
    assert r.status_code == 404
    # The app host still answers its own routes.
    assert world["anon"].get("/healthz").status_code == 200


def test_bad_tokens_give_404(world: dict) -> None:
    blob = world["blob"]
    box = SecretBox(world["settings"].secret_store_key)
    part = _parts(world, "38")[0]
    ref = AttachmentRef(part["blobId"], "a.html", "text/html", 10)
    now = time.time()
    good = content.make_token(box, world["uid"], "own", ref, False, now)
    assert blob.get(f"/content/{good}").status_code == 200
    expired = content.make_token(box, world["uid"], "own", ref, False, now - 301)
    far = content.make_token(box, world["uid"], "own", ref, False, now + 3600)
    other_key = content.make_token(SecretBox(os.urandom(32)), world["uid"], "own", ref, False, now)
    changed = good[:-4] + ("AAAA" if not good.endswith("AAAA") else "BBBB")
    no_user = content.make_token(box, 999_999, "own", ref, False, now)
    no_blob = content.make_token(box, world["uid"], "own", AttachmentRef("nope", "a", "", 1), False, now)
    for token in (expired, far, other_key, changed, no_user, no_blob, "x" * 50, good + "/x"):
        assert blob.get(f"/content/{token}").status_code == 404, token[:12]
    assert content.read_token(box, good, now)["b"] == part["blobId"]
    payload = json.dumps(
        {
            "u": world["uid"],
            "a": "scout",
            "b": part["blobId"],
            "n": "a",
            "t": "",
            "i": False,
            "x": int(now) + 60,
        }
    )
    forged = (
        base64.urlsafe_b64encode(box.encrypt(payload.encode(), content.TOKEN_CONTEXT)).rstrip(b"=").decode()
    )
    assert content.read_token(box, forged, now) is None
    with psycopg.connect(world["dsn"], autocommit=True) as su:
        su.execute("UPDATE auth.app_user SET disabled_at = now() WHERE id = %s", (world["uid"],))
        try:
            assert blob.get(f"/content/{good}").status_code == 404
        finally:
            su.execute("UPDATE auth.app_user SET disabled_at = NULL WHERE id = %s", (world["uid"],))


def test_content_config_rules() -> None:
    app = "https://app.scoutguide.net"
    assert content.load_content_config(app, {}).host == "content.scoutguide.net"
    for bad in (
        "http://content.scoutguide.net",
        app,
        "https://content.scoutguide.net/x",
        "https://c.example:8443",
        "x",
    ):
        assert content.load_content_config(app, {content.ENV_CONTENT_ORIGIN: bad}).origin is None


def test_explorer_and_readonly_cannot_read_the_sender_table(world: dict) -> None:
    for role in ("scout_explorer", "scout_readonly"):
        dsn = psycopg.conninfo.make_conninfo(world["dsn"], user=role, password=ROLE_PASSWORD)
        with psycopg.connect(dsn) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT * FROM ops.mail_image_sender")
