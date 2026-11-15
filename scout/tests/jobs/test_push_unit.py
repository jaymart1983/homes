"""Unit tests of the Web Push module (work package MOB-01). No test sends a request.

Checks:
- The aes128gcm body (RFC 8291) decrypts with the reference library http_ece, and it is byte-equal to the
  http_ece output for the same salt and sender key.
- The VAPID JWT (RFC 8292) has a valid ES256 signature, the origin of the endpoint as "aud", and the subject.
- Key loading refuses bad keys. Error texts hold no key value.
- The payload holds an app path only. A portal host name in a text removes the text (E-8).
"""

from __future__ import annotations

import json
import os
import time

import http_ece
import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from scout.jobs import push


def _browser() -> tuple[ec.EllipticCurvePrivateKey, str, bytes, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    auth = os.urandom(16)
    return key, push.b64u(push.public_raw(key.public_key())), auth, push.b64u(auth)


def test_body_decrypts_with_the_reference_library() -> None:
    key, p256dh, auth, auth_text = _browser()
    message = json.dumps({"title": "New match", "body": "1 Test St", "url": "/?listing=1"}).encode()
    body = push.encrypt(message, p256dh, auth_text)
    assert body[:16] != b"\x00" * 16
    assert int.from_bytes(body[16:20], "big") == push.RECORD_SIZE
    assert body[20] == 65
    assert http_ece.decrypt(body, private_key=key, auth_secret=auth, version="aes128gcm") == message


def test_body_equals_the_reference_output_for_the_same_inputs() -> None:
    key, p256dh, auth, auth_text = _browser()
    sender = ec.generate_private_key(ec.SECP256R1())
    salt = os.urandom(16)
    message = b'{"title":"x"}'
    ours = push.encrypt(message, p256dh, auth_text, salt=salt, sender_key=sender)
    reference = http_ece.encrypt(
        message,
        salt=salt,
        private_key=sender,
        dh=push.public_raw(key.public_key()),
        auth_secret=auth,
        version="aes128gcm",
    )
    assert ours == reference


@pytest.mark.parametrize(
    ("p256dh", "auth"),
    [
        ("AAAA", push.b64u(b"x" * 16)),
        (push.b64u(b"\x04" + b"\x01" * 64), push.b64u(b"x" * 16)),
        (None, push.b64u(b"x" * 8)),
    ],
)
def test_bad_subscription_keys_are_refused(p256dh: str | None, auth: str) -> None:
    if p256dh is None:
        p256dh = _browser()[1]
    with pytest.raises(push.PushConfigError):
        push.encrypt(b"{}", p256dh, auth)


def test_a_large_payload_is_refused() -> None:
    _, p256dh, _, auth = _browser()
    with pytest.raises(push.PushConfigError):
        push.encrypt(b"x" * (push.MAX_PAYLOAD_BYTES + 1), p256dh, auth)


def _verify_jwt(token: str, public: ec.EllipticCurvePublicKey) -> dict:
    header, claims, signature = token.split(".")
    raw = push.b64u_decode(signature)
    assert len(raw) == 64
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    public.verify(der, f"{header}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
    assert json.loads(push.b64u_decode(header)) == {"typ": "JWT", "alg": "ES256"}
    return json.loads(push.b64u_decode(claims))


def test_vapid_authorization_header() -> None:
    private, public = push.generate_vapid_keys()
    vapid = push.load_vapid(
        {"SCOUT_VAPID_PRIVATE_KEY": private, "SCOUT_VAPID_SUBJECT": "mailto:owner@example.org"}
    )
    assert vapid is not None
    assert vapid.public_key_b64 == public
    now = time.time()
    value = vapid.authorization("https://web.push.apple.com/QGuQyavXutnMH:abc", now=now)
    assert value.startswith("vapid t=")
    token, key = value[len("vapid t=") :].split(", k=")
    assert key == public
    claims = _verify_jwt(token, push.load_public_key(public))
    assert claims["aud"] == "https://web.push.apple.com"
    assert claims["sub"] == "mailto:owner@example.org"
    assert int(now) < claims["exp"] <= int(now) + 24 * 3600
    with pytest.raises(InvalidSignature):
        _verify_jwt(token, ec.generate_private_key(ec.SECP256R1()).public_key())


def test_vapid_from_env_and_file(tmp_path) -> None:  # type: ignore[no-untyped-def]
    assert push.load_vapid({}) is None
    private, public = push.generate_vapid_keys()
    path = tmp_path / "vapid"
    path.write_text(private + "\n")
    vapid = push.load_vapid({"SCOUT_VAPID_PRIVATE_KEY_FILE": str(path)})
    assert vapid is not None and vapid.public_key_b64 == public
    assert vapid.subject == push.DEFAULT_SUBJECT
    assert private not in repr(vapid)


@pytest.mark.parametrize(
    "env",
    [
        {"SCOUT_VAPID_PRIVATE_KEY": "not-a-key!!"},
        {"SCOUT_VAPID_PRIVATE_KEY": push.b64u(b"\x01" * 31)},
        {"SCOUT_VAPID_PRIVATE_KEY": push.b64u(b"\xff" * 32)},
        {"SCOUT_VAPID_PRIVATE_KEY": "PLACEHOLDER", "SCOUT_VAPID_SUBJECT": "owner@example.org"},
    ],
)
def test_bad_vapid_settings_are_refused(env: dict[str, str]) -> None:
    if env["SCOUT_VAPID_PRIVATE_KEY"] == "PLACEHOLDER":
        env = dict(env, SCOUT_VAPID_PRIVATE_KEY=push.generate_vapid_keys()[0])
    with pytest.raises(push.PushConfigError) as info:
        push.load_vapid(env)
    assert env["SCOUT_VAPID_PRIVATE_KEY"] not in str(info.value)


def test_push_tick_without_a_key_logs_no_value() -> None:
    tick = push.PushTick.from_env({"SCOUT_VAPID_PRIVATE_KEY": "bad"})
    assert tick.vapid is None


def test_push_tick_checks_the_public_key_of_worker_env(caplog: pytest.LogCaptureFixture) -> None:
    private, public = push.generate_vapid_keys()
    other_public = push.generate_vapid_keys()[1]
    # The public key belongs to the private key. The worker sends.
    tick = push.PushTick.from_env({"SCOUT_VAPID_PRIVATE_KEY": private, "SCOUT_VAPID_PUBLIC_KEY": public})
    assert tick.vapid is not None and tick.vapid.public_key_b64 == public
    # Padded base64 of the same key also agrees.
    padded = public.replace("-", "+").replace("_", "/") + "=" * (-len(public) % 4)
    assert (
        push.PushTick.from_env({"SCOUT_VAPID_PRIVATE_KEY": private, "SCOUT_VAPID_PUBLIC_KEY": padded}).vapid
        is not None
    )
    # A public key of an other pair: the worker sends nothing and logs an error with no key value.
    caplog.clear()
    tick = push.PushTick.from_env(
        {"SCOUT_VAPID_PRIVATE_KEY": private, "SCOUT_VAPID_PUBLIC_KEY": other_public}
    )
    assert tick.vapid is None
    assert any(r.levelname == "ERROR" and "do not match" in r.getMessage() for r in caplog.records)
    assert all(private not in r.getMessage() for r in caplog.records)
    # A public key that is not valid: the worker sends nothing.
    assert (
        push.PushTick.from_env(
            {"SCOUT_VAPID_PRIVATE_KEY": private, "SCOUT_VAPID_PUBLIC_KEY": "not-a-key"}
        ).vapid
        is None
    )
    # No public key in worker.env: the worker sends and logs a warning.
    caplog.clear()
    tick = push.PushTick.from_env({"SCOUT_VAPID_PRIVATE_KEY": private})
    assert tick.vapid is not None
    assert any(
        r.levelname == "WARNING" and "SCOUT_VAPID_PUBLIC_KEY" in r.getMessage() for r in caplog.records
    )


def test_payload_holds_an_app_path_and_no_portal_host() -> None:
    p = push.make_payload("New match", "1 Test St", "https://www.redfin.com/x", "ss-1")
    assert p["url"] == "/"
    p = push.make_payload("New match", "See https://photos.zillowstatic.com/fp/a.jpg", "//evil", "ss-1")
    assert p == {"title": "New match", "body": push.GENERIC_BODY, "url": "/", "tag": "ss-1"}
    p = push.make_payload("x" * 500, "y" * 500, "/?listing=5", "t" * 100)
    assert len(p["title"]) == push.MAX_TITLE and len(p["body"]) == push.MAX_BODY
    assert p["url"] == "/?listing=5" and len(p["tag"]) == 64


def test_match_payload_text() -> None:
    one = {
        "id": 7,
        "address_line": "7 Test St",
        "city": "Sandy",
        "list_price": 650000,
        "beds": 4,
        "baths": 2.5,
        "sqft": 2800,
    }
    p = push.match_payload("East bench", [one], 3)
    assert p == {
        "title": "New match: East bench",
        "body": "7 Test St, Sandy: $650,000, 4 bd, 2.5 ba, 2,800 sq ft",
        "url": "/l/7",  # DL-01: the deep link form of section 7.5.
        "tag": "ss-3",
    }
    two = push.match_payload("East bench", [one, {**one, "id": 8}], 3)
    assert two["title"] == "2 new matches: East bench" and two["url"] == "/feed"
    assert two["body"].startswith("First: 7 Test St")


def test_push_headers() -> None:
    vapid = push.Vapid(private_key=push.load_private_key(push.generate_vapid_keys()[0]))
    headers = dict(push.push_headers(vapid, "https://fcm.googleapis.com/fcm/send/abc", tag="ss-1:x"))
    assert headers["content-encoding"] == "aes128gcm"
    assert headers["ttl"] == str(push.TTL_S)
    assert headers["topic"] == "ss-1x"
    assert headers["authorization"].startswith("vapid t=")


def test_key_command_prints_a_valid_pair(capsys) -> None:  # type: ignore[no-untyped-def]
    assert push.main(["keys"]) == 0
    lines = dict(
        line.split("=", 1)
        for line in capsys.readouterr().out.splitlines()
        if line and not line.startswith("#")
    )
    vapid = push.load_vapid({"SCOUT_VAPID_PRIVATE_KEY": lines["SCOUT_VAPID_PRIVATE_KEY"]})
    assert vapid is not None and vapid.public_key_b64 == lines["SCOUT_VAPID_PUBLIC_KEY"]
    assert push.main([]) == 2
