"""M6: the hostile mail set against the backend sanitizer and the HTML view (design 9.3, 11 and row M6).

An independent parser (html.parser) reads each result and checks the allow lists. The view tests use the
fake mail server. They prove that a hostile message causes no request to a host that the message names.
"""

from __future__ import annotations

import asyncio
import re
import socket
from html.parser import HTMLParser

import pytest

from scout.egress.mail_jmap import JmapTransport
from scout.mail import sanitize
from scout.mail.accounts import MailAccess
from scout.mail.jmap import JmapAccount, JmapClient
from scout.mail.sanitize import InlineImage, image_target, link_target, sanitize_css, sanitize_html
from scout.mail.service import MailNotFound, MailService
from scout.mail.view import MailView
from tests.mail.fake_jmap import API_URL
from tests.mail.fake_m6 import NEWSLETTER, FakeJmapM6, hostile_files

KEY = "API_m6-user-a-0123456789"
KEY_B = "API_m6-user-b-0123456789"
KEY_AL = "API_m6-alerts-0123456789"
PROXY = "https://img.scoutguide.net"
DATA_RE = re.compile(r"^data:image/(jpeg|png|gif|webp);base64,[A-Za-z0-9+/]+={0,2}$")
FILES = hostile_files()


def signer(url: str) -> str:
    return f"{PROXY}/m/signed?e=1&s=2"


class Checker(HTMLParser):
    """Collect each rule violation of one sanitized fragment."""

    def __init__(self, proxy_allowed: bool) -> None:
        super().__init__(convert_charrefs=True)
        self.proxy_allowed = proxy_allowed
        self.bad: list[str] = []
        self.tags: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)
        if tag not in sanitize.ALLOWED_TAGS:
            self.bad.append(f"tag {tag}")
        allowed = sanitize.GLOBAL_ATTRIBUTES | sanitize.TAG_ATTRIBUTES.get(tag, frozenset())
        if tag == "a":
            allowed = allowed | {"rel", "target"}
        for name, value in attrs:
            value = value or ""
            if name.startswith("on") or name not in allowed:
                self.bad.append(f"attribute {tag}[{name}]")
            if name == "href" and not re.match(r"^(https?://[^/\s]|mailto:)", value):
                self.bad.append(f"href {value[:60]}")
            if name == "src":
                ok = DATA_RE.fullmatch(value) or (self.proxy_allowed and value.startswith(PROXY + "/m/"))
                if not ok:
                    self.bad.append(f"src {value[:60]}")
            if name == "style" and re.search(r"(?i)url|expression|\\|@|position|javascript", value):
                self.bad.append(f"style {value[:60]}")
            if name == "target" and value != "_blank":
                self.bad.append(f"target {value}")
            if name != "href" and re.search(r"(?i)evil\.example|javascript:|//", value) and name != "src":
                self.bad.append(f"address in {tag}[{name}]")

    def handle_comment(self, data: str) -> None:
        self.bad.append("comment")

    def handle_decl(self, decl: str) -> None:
        self.bad.append("declaration")


class Shape(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.items: list[object] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.items.append((tag, sorted(attrs)))

    def handle_endtag(self, tag: str) -> None:
        self.items.append("/" + tag)

    def handle_data(self, data: str) -> None:
        self.items.append(data)


def shape(html: str) -> list[object]:
    reader = Shape()
    reader.feed(html)
    reader.close()
    return reader.items


def html_of(path) -> str:
    fake = FakeJmapM6()
    fake.add_account("acc", "owner@scoutguide.net", KEY)
    return fake.add_eml("acc", path.read_bytes())["_html"] or ""


def check(html: str, proxy_allowed: bool) -> Checker:
    checker = Checker(proxy_allowed)
    checker.feed(html)
    checker.close()
    assert checker.bad == []
    return checker


def test_the_hostile_set_has_30_messages_or_more() -> None:
    assert len(FILES) >= 30


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
@pytest.mark.parametrize("images", [False, True], ids=["blocked", "shown"])
def test_hostile_message_gives_only_allowed_markup(path, images: bool) -> None:
    raw = html_of(path)
    assert raw
    result = sanitize_html(raw, signer=signer if images else None)
    check(result.html, images)
    low = result.html.lower()
    for word in (
        "<script",
        "<iframe",
        "<form",
        "<svg",
        "<math",
        "<style",
        "<meta",
        "<base",
        "<link",
        "<object",
    ):
        assert word not in low
    assert "scout-pwned" not in low or "<" not in low.split("scout-pwned")[0][-1:]
    # The style sheet text cannot leave its style element and names no resource.
    assert "<" not in result.css and "\\" not in result.css
    assert not re.search(r"(?i)url\s*\(|@import|@font-face|expression|image-set", result.css)
    # A second pass does not change the result. A change shows a parse difference (mutation).
    # The order of the attributes can change, so compare the parsed form.
    if not images:
        assert shape(sanitize_html(result.html).html) == shape(result.html)
        assert PROXY not in result.html


def test_images_are_blocked_and_counted_without_a_signer() -> None:
    raw = html_of(next(p for p in FILES if p.stem.startswith("14-")))
    result = sanitize_html(raw)
    assert result.blocked_images == 2 and result.proxied_images == 0
    assert "evil.example" not in result.html
    shown = sanitize_html(raw, signer=signer)
    assert shown.proxied_images == 2 and shown.blocked_images == 0
    assert shown.html.count(PROXY + "/m/") == 2 and "evil.example" not in shown.html


def test_internal_and_portal_images_never_get_a_proxy_url() -> None:
    for prefix in ("35-", "36-"):
        raw = html_of(next(p for p in FILES if p.stem.startswith(prefix)))
        result = sanitize_html(raw, signer=signer)
        assert result.proxied_images == 0
        assert PROXY not in result.html


@pytest.mark.parametrize(
    "url",
    [
        "http://192.168.1.1/a.png",
        "http://localhost/a.png",
        "https://localhost./a.png",
        "http://[::1]/a.png",
        "http://2130706433/a.png",
        "http://0x7f.1/a.png",
        "https://example.org:8443/a.png",
        "https://user@example.org/a.png",
        "https://app.scoutguide.net/api/x",
        "https://img.scoutguide.net/r/m/photo/1.jpg",
        "https://ssl.cdn-redfin.com/photo/1/a.jpg",
        "https://photos.zillowstatic.com/fp/a.jpg",
        "https://unraid.local/a.png",
        "https://intranet/a.png",
        "ftp://example.org/a.png",
        "//example.org/a.png",
        "/a.png",
        "https://exa mple.org/a.png",
        "https://example.org\\@evil.example/a.png",
        "https://xn--e1afmkfd.xn--p1aiа/a.png",
        "https://example.org/" + "a" * 2100,
        "",
    ],
)
def test_image_target_refuses(url: str) -> None:
    assert image_target(url) is None


def test_image_target_accepts_and_normalizes() -> None:
    assert (
        image_target("HTTPS://News.Example.ORG/img/a.jpg?x=1#frag")
        == "https://news.example.org/img/a.jpg?x=1"
    )
    assert image_target("http://example.org") == "http://example.org/"
    assert image_target("https://example.org:443/a.png") == "https://example.org/a.png"


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        " JaVaScript:alert(1)",
        "data:text/html,x",
        "/login",
        "//evil.example/",
        "vbscript:x",
        "file:///etc/passwd",
        "tel:+1",
        "https://user:pw@evil.example/",
        "java\tscript:alert(1)",
        "https://",
        "blob:x",
    ],
)
def test_link_target_refuses(url: str) -> None:
    assert link_target(url) is None


def test_css_rules() -> None:
    css = sanitize_css(
        "p{color:red}/* c */ a{background:URL( 'https://evil.example/a' )} @IMPORT 'x.css'; "
        "b{background:u\\72l(https://evil.example/b)} </style><script>1</script> @font-face{src:url(x)}"
        " i{width:expression(alert(1))} u{background:ururl(l(https://evil.example/c))}"
    )
    assert "p{color:red}" in css
    assert "<" not in css and "\\" not in css
    assert not re.search(r"(?i)url\s*\(|@import|@font-face|expression", css)


def test_newsletter_keeps_styles_and_approved_images() -> None:
    fake = FakeJmapM6()
    fake.add_account("acc", "owner@scoutguide.net", KEY)
    item = fake.add_eml("acc", NEWSLETTER.read_bytes())
    png = fake.accounts["acc"].blobs[item["attachments"][0]["blobId"]][0]
    inline = {"banner@news.example.org": InlineImage("image/png", png)}
    blocked = sanitize_html(item["_html"], inline=inline)
    check(blocked.html, False)
    assert ".hero{background-color:#113355" in blocked.css and "@media" in blocked.css
    assert 'class="hero"' in blocked.html and 'style="color:#113355;font-size:16px"' in blocked.html
    assert blocked.blocked_images == 1 and "data:image/png;base64," in blocked.html
    assert 'href="https://news.example.org/read?id=7"' in blocked.html
    assert 'rel="noopener noreferrer nofollow"' in blocked.html and 'target="_blank"' in blocked.html
    shown = sanitize_html(item["_html"], inline=inline, signer=signer)
    check(shown.html, True)
    assert shown.proxied_images == 1 and "news.example.org/img" not in shown.html


# ---------------------------------------------------------------- the view against the fake server


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> dict:
    fake = FakeJmapM6()
    fake.add_account("accA", "owner@scoutguide.net", KEY)
    fake.add_account("accB", "wife@scoutguide.net", KEY_B)
    fake.add_account("accAl", "alerts@scoutguide.net", KEY_AL)
    quarantine = fake.add_mailbox("accAl", "Quarantine")
    ids = {p.stem: fake.add_eml("accA", p.read_bytes())["id"] for p in FILES}
    ids["news"] = fake.add_eml("accA", NEWSLETTER.read_bytes())["id"]
    ids["junk"] = fake.add_eml("accA", NEWSLETTER.read_bytes(), role="junk")["id"]
    ids["wife"] = fake.add_eml("accB", NEWSLETTER.read_bytes())["id"]
    ids["alert"] = fake.add_eml("accAl", NEWSLETTER.read_bytes())["id"]
    ids["hidden"] = fake.add_eml("accAl", NEWSLETTER.read_bytes(), mailbox_id=quarantine)["id"]
    ids["plain"] = fake.add_email("accA", "Plain", "Only text.")["id"]

    # Guard: a connection outside the mock transport fails the test.
    def refuse(*args, **kwargs):
        raise AssertionError("A mail function tried to open a network connection.")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    service = MailService(JmapClient(JmapTransport(API_URL, transport=fake.transport())))
    access = MailAccess(
        user_id=1,
        own=JmapAccount("accA", KEY, "owner"),
        own_address="owner@scoutguide.net",
        alerts=JmapAccount("accAl", KEY_AL, "alerts"),
        alerts_address="alerts@scoutguide.net",
    )
    return {"fake": fake, "view": MailView(service), "access": access, "ids": ids}


def run(coro):
    return asyncio.run(coro)


def test_hostile_set_causes_no_request_that_a_message_names(world: dict) -> None:
    view, access, fake = world["view"], world["access"], world["fake"]
    for path in FILES:
        for sign in (None, signer):
            out = run(view.message_html(access, "own", world["ids"][path.stem], signer=sign))
            check(out["html"], sign is not None)
    # The only host is the mail server. The only paths are the JMAP API and the blob download.
    assert fake.hosts == {"172.30.240.2"}
    assert all(p == "/jmap/" or p.startswith("/jmap/download/accA/") for p in fake.paths)


def test_cid_image_becomes_a_data_address_and_svg_does_not(world: dict) -> None:
    out = run(world["view"].message_html(world["access"], "own", world["ids"]["24-cid-inline"]))
    assert out["html"].count("data:image/png;base64,") == 1
    assert "svg+xml" not in out["html"].lower() and "cid:" not in out["html"]
    downloads = [p for p in world["fake"].paths if "/download/" in p]
    assert len(downloads) == 1


def test_view_gives_sender_and_junk_gets_no_proxy_url(world: dict) -> None:
    view, access, ids = world["view"], world["access"], world["ids"]
    out = run(view.message_html(access, "own", ids["news"], signer=signer))
    assert out["sender"] == "news@news.example.org" and out["proxied_images"] == 1 and not out["junk"]
    junk = run(view.message_html(access, "own", ids["junk"], signer=signer))
    assert junk["junk"] and junk["proxied_images"] == 0 and PROXY not in junk["html"]


def test_view_scopes(world: dict) -> None:
    view, access, ids = world["view"], world["access"], world["ids"]
    assert run(view.message_html(access, "alerts", ids["alert"]))["html"]
    for scope, key in (("own", "wife"), ("alerts", "hidden"), ("own", "alert"), ("own", "plain")):
        with pytest.raises(MailNotFound):
            run(view.message_html(access, scope, ids[key]))
    with pytest.raises(MailNotFound):
        run(view.attachment(access, "own", ids["wife"], "p1"))


def test_attachment_lookup_cleans_the_name(world: dict) -> None:
    view, access, fake = world["view"], world["access"], world["fake"]
    email_id = world["ids"]["38-attachments"]
    parts = fake.accounts["accA"].emails[email_id]["attachments"]
    assert [p["type"] for p in parts] == ["text/html", "image/svg+xml", "application/pdf"]
    ref = run(view.attachment(access, "own", email_id, parts[2]["partId"]))
    assert "\r" not in ref.name and "\n" not in ref.name and ref.name.endswith(".pdf")
    assert ref.media_type == "application/pdf" and ref.blob_id == parts[2]["blobId"]
    with pytest.raises(MailNotFound):
        run(view.attachment(access, "own", email_id, "p99"))


def test_mail_image_contract() -> None:
    import json
    from pathlib import Path

    from scout.api import content, photos

    contract = json.loads(
        (Path(__file__).resolve().parents[2] / "contracts" / "img-proxy-signing.json").read_text("utf-8")
    )["mail"]
    key = bytes(range(32))
    v = contract["vector"]
    url = content.mail_image_url(key, v["target"], v["expiry"], "https://img.scoutguide.net")
    assert url == f"https://img.scoutguide.net{v['path']}?e={v['expiry']}&s={v['signature']}"
    assert photos.url_signature(key, "mail", "-", v["path"], v["expiry"]) == v["signature"]
    for target in contract["valid_targets"]:
        assert image_target(target) is not None, target
    for target in contract["invalid_targets"]:
        assert image_target(target) is None, target
        assert content.mail_image_url(key, target, v["expiry"], "https://img.scoutguide.net") is None
    assert content.mail_image_expiry(1767225601) == 1767229200 + 3600
    assert content.MAIL_IMAGE_TTL_S + 3600 <= contract["max_expiry_seconds"]
