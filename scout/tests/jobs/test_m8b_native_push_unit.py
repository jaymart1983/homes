"""Unit tests of the native push senders (work package M8b, design subsystem-mail.md section 9.6).

Checks:
- APNs: the provider token is an ES256 JWT with the Key ID and the Team ID. The worker uses one token for
  40 minutes. The request has the topic, the push type "alert" and a collapse ID of 64 bytes or fewer.
- APNs body: the title, the text, the badge, the thread ID and the app path. It never holds an image.
- FCM: the assertion is an RS256 JWT for the Google token host. The message has the form of
  docs/rebuild/runbooks/mob-03-android.md step 7, with the channel scout_mail for a mail notification.
- The loaders refuse a bad key, a bad Key ID, a bad Team ID and a service account with an other token host.
- No repr, log line or error text holds a key or a token.
- Each response status maps to one verdict.
- A device token has the form of its platform.

No test sends a request.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from scout.jobs import push
from scout.jobs import push_native as native

KEY_ID = "ABC123DEFG"
TEAM_ID = "TEAM456XYZ"
IOS_TOKEN = "ab" * 32
FCM_TOKEN = "dQw4w9WgXcQ:APA91b" + "x" * 120


def p8() -> tuple[ec.EllipticCurvePrivateKey, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode("ascii")
    return key, pem


@pytest.fixture(scope="module")
def rsa_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def account_json(key: rsa.RSAPrivateKey, **change: object) -> str:
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode("ascii")
    data: dict[str, object] = {
        "type": "service_account",
        "project_id": "scout-test-1234",
        "private_key_id": "0123456789abcdef",
        "private_key": pem,
        "client_email": "firebase-adminsdk@scout-test-1234.iam.gserviceaccount.com",
        "token_uri": "https://oauth2.googleapis.com/token",
    }
    data.update(change)
    return json.dumps(data)


def jwt_parts(token: str) -> tuple[dict, dict, bytes, bytes]:
    header, claims, sig = token.split(".")
    return (
        json.loads(push.b64u_decode(header)),
        json.loads(push.b64u_decode(claims)),
        push.b64u_decode(sig),
        f"{header}.{claims}".encode("ascii"),
    )


# ---------------------------------------------------------------- APNs


def test_apns_token_is_an_es256_jwt_with_key_id_and_team_id() -> None:
    key, _ = p8()
    apns = native.Apns(private_key=key, key_id=KEY_ID, team_id=TEAM_ID)
    header, claims, sig, signed = jwt_parts(apns.token(now=1_800_000_000))
    assert header == {"alg": "ES256", "kid": KEY_ID}
    assert claims == {"iss": TEAM_ID, "iat": 1_800_000_000}
    der = encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big"))
    key.public_key().verify(der, signed, ec.ECDSA(hashes.SHA256()))


def test_apns_token_is_used_again_for_40_minutes() -> None:
    key, _ = p8()
    apns = native.Apns(private_key=key, key_id=KEY_ID, team_id=TEAM_ID)
    first = apns.token(now=1000.0)
    # APNs refuses a new token more than one time in 20 minutes, and a token older than 60 minutes.
    assert apns.token(now=1000.0 + 39 * 60) == first
    later = apns.token(now=1000.0 + 41 * 60)
    assert later != first and jwt_parts(later)[1]["iat"] == 1000 + 41 * 60
    apns.reset_token()
    assert jwt_parts(apns.token(now=5000.0))[1]["iat"] == 5000


def test_apns_request_parts() -> None:
    key, _ = p8()
    apns = native.Apns(private_key=key, key_id=KEY_ID, team_id=TEAM_ID)
    assert apns.url(IOS_TOKEN) == f"https://api.push.apple.com/3/device/{IOS_TOKEN}"
    sandbox = native.Apns(private_key=key, key_id=KEY_ID, team_id=TEAM_ID, environment="sandbox")
    assert sandbox.url(IOS_TOKEN) == f"https://api.sandbox.push.apple.com/3/device/{IOS_TOKEN}"
    headers = dict(apns.headers("mail-" + "t" * 100, now=1000.0))
    assert headers["authorization"] == "bearer " + apns.token(now=1000.0)
    assert headers["apns-topic"] == "net.scoutguide.app"
    assert headers["apns-push-type"] == "alert"
    assert headers["apns-priority"] == "10"
    assert int(headers["apns-expiration"]) == 1000 + push.TTL_S
    assert len(headers["apns-collapse-id"].encode()) == 64
    assert headers["content-type"] == "application/json"
    with pytest.raises(push.PushConfigError):
        apns.url("not-a-token/../x")


def test_apns_body_for_mail() -> None:
    message = push.mail_payload("Anna Example", "Offer for 9 New St", "T12", hide=False, badge=3)
    assert native.apns_body(message) == {
        "aps": {
            "alert": {"title": "Anna Example", "body": "Offer for 9 New St"},
            "sound": "default",
            "thread-id": "mail-T12",
            "badge": 3,
        },
        "link": "/mail/T12",
    }


def test_apns_body_with_hide_holds_only_new_mail() -> None:
    message = push.mail_payload("Anna Example", "Offer for 9 New St", "T12", hide=True, badge=0)
    body = native.apns_body(message)
    assert body["aps"]["alert"] == {"title": "New mail"}
    # Badge 0 clears the badge. It must be in the body.
    assert body["aps"]["badge"] == 0
    text = json.dumps(body)
    assert "Anna" not in text and "Offer" not in text


def test_apns_body_without_badge_keeps_the_badge_of_the_phone() -> None:
    body = native.apns_body(push.make_payload("New match: East", "9 New St", "/l/7", "ss-1"))
    assert "badge" not in body["aps"]
    assert body["link"] == "/l/7"
    text = json.dumps(body)
    assert "mutable-content" not in text and "image" not in text and "http" not in text


def test_load_apns_from_env_and_file(tmp_path: Path) -> None:
    key, pem = p8()
    assert native.load_apns({}) is None
    path = tmp_path / "apns_key"
    path.write_text(pem, encoding="ascii")
    env = {"SCOUT_APNS_KEY_FILE": str(path), "SCOUT_APNS_KEY_ID": KEY_ID, "SCOUT_APNS_TEAM_ID": TEAM_ID}
    apns = native.load_apns(env)
    assert apns is not None and apns.environment == "production" and apns.topic == "net.scoutguide.app"
    assert apns.private_key.private_numbers() == key.private_numbers()
    assert "PRIVATE" not in repr(apns) and "private_key" not in repr(apns)
    sandbox = native.load_apns({**env, "SCOUT_APNS_ENV": "sandbox"})
    assert sandbox is not None and sandbox.host == "api.sandbox.push.apple.com"
    # An empty secret file means: APNs is not set.
    path.write_text("", encoding="ascii")
    assert native.load_apns(env) is None


@pytest.mark.parametrize(
    "change",
    [
        {"SCOUT_APNS_KEY_ID": ""},
        {"SCOUT_APNS_KEY_ID": "short"},
        {"SCOUT_APNS_TEAM_ID": ""},
        {"SCOUT_APNS_TEAM_ID": "has space 1"},
        {"SCOUT_APNS_ENV": "test"},
        {"SCOUT_APNS_TOPIC": "bad topic"},
        {"SCOUT_APNS_KEY": "-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----"},
    ],
)
def test_bad_apns_settings_are_refused(change: dict[str, str]) -> None:
    _, pem = p8()
    env = {"SCOUT_APNS_KEY": pem, "SCOUT_APNS_KEY_ID": KEY_ID, "SCOUT_APNS_TEAM_ID": TEAM_ID, **change}
    with pytest.raises(push.PushConfigError) as info:
        native.load_apns(env)
    assert "BEGIN" not in str(info.value)


def test_an_rsa_key_is_not_an_apns_key(rsa_key: rsa.RSAPrivateKey) -> None:
    pem = json.loads(account_json(rsa_key))["private_key"]
    env = {"SCOUT_APNS_KEY": pem, "SCOUT_APNS_KEY_ID": KEY_ID, "SCOUT_APNS_TEAM_ID": TEAM_ID}
    with pytest.raises(push.PushConfigError):
        native.load_apns(env)


@pytest.mark.parametrize(
    ("status", "reason", "kind"),
    [
        (200, "", "sent"),
        (400, "BadDeviceToken", "refused"),
        (400, "DeviceTokenNotForTopic", "gone"),
        (400, "BadCollapseId", "refused"),
        (400, "", "refused"),
        (403, "InvalidProviderToken", "provider_auth"),
        (403, "ExpiredProviderToken", "provider_auth"),
        (404, "BadPath", "refused"),
        (410, "Unregistered", "gone"),
        (410, "ExpiredToken", "gone"),
        (413, "PayloadTooLarge", "refused"),
        (429, "TooManyRequests", "retry"),
        (429, "TooManyProviderTokenUpdates", "retry"),
        (500, "InternalServerError", "retry"),
        (503, "Shutdown", "retry"),
    ],
)
def test_apns_verdicts(status: int, reason: str, kind: str) -> None:
    body = json.dumps({"reason": reason}).encode() if reason else b""
    verdict = native.apns_verdict(status, body)
    assert verdict.kind == kind
    if reason:
        assert reason in (verdict.error or "")


def test_apns_verdict_does_not_copy_unknown_text() -> None:
    verdict = native.apns_verdict(400, json.dumps({"reason": "<script>secret text</script>"}).encode())
    assert verdict.kind == "refused" and "secret" not in (verdict.error or "")
    assert native.apns_verdict(400, b"\xff\xfe not json").kind == "refused"


# ---------------------------------------------------------------- FCM


def test_fcm_assertion_is_an_rs256_jwt_for_the_token_host(rsa_key: rsa.RSAPrivateKey) -> None:
    fcm = native.load_fcm({"SCOUT_FCM_SERVICE_ACCOUNT": account_json(rsa_key)})
    assert fcm is not None
    header, claims, sig, signed = jwt_parts(fcm.assertion(now=1_800_000_000))
    assert header == {"alg": "RS256", "typ": "JWT", "kid": "0123456789abcdef"}
    assert claims == {
        "iss": "firebase-adminsdk@scout-test-1234.iam.gserviceaccount.com",
        "scope": "https://www.googleapis.com/auth/firebase.messaging",
        "aud": "https://oauth2.googleapis.com/token",
        "iat": 1_800_000_000,
        "exp": 1_800_000_000 + 3600,
    }
    rsa_key.public_key().verify(sig, signed, padding.PKCS1v15(), hashes.SHA256())
    assert fcm.send_url == "https://fcm.googleapis.com/v1/projects/scout-test-1234/messages:send"
    assert "BEGIN" not in repr(fcm) and "private_key=" not in repr(fcm)


def test_fcm_access_token_cache(rsa_key: rsa.RSAPrivateKey) -> None:
    fcm = native.load_fcm({"SCOUT_FCM_SERVICE_ACCOUNT": account_json(rsa_key)})
    assert fcm is not None
    assert fcm.access_token(now=100.0) is None
    fcm.store_token(
        {"access_token": "ya29.test-token", "expires_in": 3599, "token_type": "Bearer"}, now=100.0
    )
    assert fcm.access_token(now=100.0) == "ya29.test-token"
    # The worker gets a new token 5 minutes before the end.
    assert fcm.access_token(now=100.0 + 3599 - 301) == "ya29.test-token"
    assert fcm.access_token(now=100.0 + 3599 - 299) is None
    fcm.store_token({"access_token": "ya29.second", "expires_in": 3599}, now=5000.0)
    fcm.reset_token()
    assert fcm.access_token(now=5000.0) is None
    assert "ya29" not in repr(fcm)


@pytest.mark.parametrize(
    "answer",
    [
        {},
        {"access_token": "", "expires_in": 3599},
        {"access_token": "has space", "expires_in": 3599},
        {"access_token": "ok-token", "expires_in": "soon"},
        {"access_token": "ok-token", "expires_in": 0},
        {"access_token": "ok-token", "expires_in": 3599, "token_type": "MAC"},
        ["list"],
    ],
)
def test_a_bad_token_answer_is_refused(rsa_key: rsa.RSAPrivateKey, answer: object) -> None:
    fcm = native.load_fcm({"SCOUT_FCM_SERVICE_ACCOUNT": account_json(rsa_key)})
    assert fcm is not None
    with pytest.raises(push.PushConfigError):
        fcm.store_token(answer, now=100.0)
    assert fcm.access_token(now=100.0) is None


def test_fcm_body_has_the_form_of_the_android_runbook() -> None:
    message = push.mail_payload("Anna Example", "Offer for 9 New St", "T12", hide=False, badge=3)
    assert native.fcm_body(message, FCM_TOKEN) == {
        "message": {
            "token": FCM_TOKEN,
            "notification": {"title": "Anna Example", "body": "Offer for 9 New St"},
            "data": {"link": "/mail/T12"},
            "android": {
                "priority": "high",
                "ttl": f"{push.TTL_S}s",
                "notification": {"channel_id": "scout_mail", "tag": "mail-T12", "notification_count": 3},
            },
        }
    }


def test_fcm_body_for_a_listing_alert_and_for_hide() -> None:
    alert = native.fcm_body(push.make_payload("New match: East", "9 New St", "/l/7", "ss-1"), FCM_TOKEN)
    assert alert["message"]["android"]["notification"] == {"channel_id": "scout_alerts", "tag": "ss-1"}
    assert "image" not in json.dumps(alert)
    hidden = native.fcm_body(push.mail_payload("Anna", "Secret", "T1", hide=True, badge=0), FCM_TOKEN)
    assert hidden["message"]["notification"] == {"title": "New mail"}
    # Android shows no number for the count 0. The app removes the mail notifications when the count is 0.
    assert "notification_count" not in hidden["message"]["android"]["notification"]
    held = native.fcm_body(push.mail_held_payload("m1"), FCM_TOKEN)
    assert held["message"]["android"]["notification"]["channel_id"] == "scout_mail"


def test_load_fcm_from_file(tmp_path: Path, rsa_key: rsa.RSAPrivateKey) -> None:
    assert native.load_fcm({}) is None
    path = tmp_path / "fcm_service_account"
    path.write_text(account_json(rsa_key), encoding="utf-8")
    fcm = native.load_fcm({"SCOUT_FCM_SERVICE_ACCOUNT_FILE": str(path)})
    assert fcm is not None and fcm.project_id == "scout-test-1234"
    path.write_text("", encoding="utf-8")
    assert native.load_fcm({"SCOUT_FCM_SERVICE_ACCOUNT_FILE": str(path)}) is None


@pytest.mark.parametrize(
    "change",
    [
        {"type": "authorized_user"},
        {"project_id": "Bad/../Project"},
        {"project_id": ""},
        {"client_email": "not an address"},
        {"private_key": "-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----"},
        # The worker sends the assertion only to the Google token host.
        {"token_uri": "https://oauth2.example.org/token"},
        {"token_uri": "http://oauth2.googleapis.com/token"},
    ],
)
def test_a_bad_service_account_is_refused(rsa_key: rsa.RSAPrivateKey, change: dict[str, object]) -> None:
    with pytest.raises(push.PushConfigError) as info:
        native.load_fcm({"SCOUT_FCM_SERVICE_ACCOUNT": account_json(rsa_key, **change)})
    assert "BEGIN" not in str(info.value)
    with pytest.raises(push.PushConfigError):
        native.load_fcm({"SCOUT_FCM_SERVICE_ACCOUNT": "{not json"})


def test_an_ec_key_is_not_a_service_account_key(rsa_key: rsa.RSAPrivateKey) -> None:
    _, pem = p8()
    with pytest.raises(push.PushConfigError):
        native.load_fcm({"SCOUT_FCM_SERVICE_ACCOUNT": account_json(rsa_key, private_key=pem)})


@pytest.mark.parametrize(
    ("status", "error", "kind"),
    [
        (200, None, "sent"),
        (400, {"status": "INVALID_ARGUMENT"}, "refused"),
        (401, {"status": "UNAUTHENTICATED"}, "provider_auth"),
        (403, {"status": "PERMISSION_DENIED"}, "provider_auth"),
        (
            403,
            {
                "status": "PERMISSION_DENIED",
                "details": [
                    {
                        "@type": "type.googleapis.com/google.firebase.fcm.v1.FcmError",
                        "errorCode": "SENDER_ID_MISMATCH",
                    }
                ],
            },
            "provider_auth",
        ),
        (
            404,
            {
                "status": "NOT_FOUND",
                "details": [
                    {
                        "@type": "type.googleapis.com/google.firebase.fcm.v1.FcmError",
                        "errorCode": "UNREGISTERED",
                    }
                ],
            },
            "gone",
        ),
        (404, None, "provider_auth"),
        (404, {"status": "NOT_FOUND"}, "provider_auth"),
        (
            400,
            {
                "status": "INVALID_ARGUMENT",
                "details": [
                    {
                        "@type": "type.googleapis.com/google.firebase.fcm.v1.FcmError",
                        "errorCode": "UNREGISTERED",
                    }
                ],
            },
            "gone",
        ),
        (429, {"status": "RESOURCE_EXHAUSTED"}, "blocked"),
        (500, {"status": "INTERNAL"}, "retry"),
        (503, {"status": "UNAVAILABLE"}, "retry"),
    ],
)
def test_fcm_verdicts(status: int, error: dict | None, kind: str) -> None:
    body = json.dumps({"error": error}).encode() if error else b"{}"
    assert native.fcm_verdict(status, body).kind == kind


def test_fcm_verdict_does_not_copy_unknown_text() -> None:
    body = json.dumps({"error": {"status": "see token ya29.secret", "message": "ya29.secret"}}).encode()
    verdict = native.fcm_verdict(400, body)
    assert "ya29" not in (verdict.error or "")


# ---------------------------------------------------------------- device tokens and the tick


@pytest.mark.parametrize(
    ("platform", "token", "valid"),
    [
        ("ios", IOS_TOKEN, True),
        ("ios", IOS_TOKEN.upper(), True),
        ("ios", "ab" * 80, True),
        ("ios", "ab" * 31, False),
        ("ios", "zz" * 32, False),
        ("ios", FCM_TOKEN, False),
        ("android", FCM_TOKEN, True),
        ("android", "x" * 31, False),
        ("android", "x" * 1025, False),
        ("android", "https://fcm.googleapis.com/fcm/send/abc" + "x" * 40, False),
        ("android", "tok en" + "x" * 40, False),
        ("web", IOS_TOKEN, False),
        ("ios", None, False),
    ],
)
def test_device_token_form(platform: str, token: object, valid: bool) -> None:
    assert native.valid_device_token(platform, token) is valid


def test_push_tick_loads_the_native_keys_and_logs_no_value(
    tmp_path: Path, rsa_key: rsa.RSAPrivateKey, caplog: pytest.LogCaptureFixture
) -> None:
    _, pem = p8()
    env = {
        "SCOUT_APNS_KEY": pem,
        "SCOUT_APNS_KEY_ID": KEY_ID,
        "SCOUT_APNS_TEAM_ID": TEAM_ID,
        "SCOUT_FCM_SERVICE_ACCOUNT": account_json(rsa_key),
    }
    tick = push.PushTick.from_env(env)
    assert [s.provider_key for s in tick.native] == ["apns", "fcm"]
    assert tick.vapid is None

    # A bad APNs setting stops only APNs. FCM still works. The log holds no key text.
    with caplog.at_level(logging.ERROR):
        tick = push.PushTick.from_env({**env, "SCOUT_APNS_KEY_ID": ""})
    assert [s.provider_key for s in tick.native] == ["fcm"]
    assert "APNs" in caplog.text and "BEGIN" not in caplog.text
    assert push.PushTick.from_env({}).native == ()


def test_the_server_and_the_phone_apps_use_the_same_names() -> None:
    """The channel IDs, the mail tag prefix, the app ID and the badge limit are equal in each part."""
    mobile = Path(__file__).resolve().parents[2] / "mobile"
    strings = (mobile / "android/app/src/main/res/values/strings.xml").read_text(encoding="utf-8")
    assert f'name="scout_channel_mail_id" translatable="false">{native.CHANNEL_MAIL}<' in strings
    assert f'name="scout_channel_alerts_id" translatable="false">{native.CHANNEL_ALERTS}<' in strings
    java = (mobile / "android/app/src/main/java/net/scoutguide/app/MailPush.java").read_text(encoding="utf-8")
    swift = (mobile / "ios/App/App/ScoutShellPlugin.swift").read_text(encoding="utf-8")
    shell = (mobile / "src/push.ts").read_text(encoding="utf-8")
    assert f"MAX_BADGE = {push.MAX_BADGE};" in java
    assert f"static let maxBadge = {push.MAX_BADGE}" in swift
    assert f"export const MAX_BADGE = {push.MAX_BADGE};" in shell
    # Each mail payload has a tag with the prefix that the apps use to find the mail notifications.
    for message in (
        push.mail_payload("A", "B", "T1", hide=False),
        push.mail_summary_payload(3),
        push.mail_held_payload("m1"),
    ):
        assert message["tag"].startswith("mail-")
        assert (
            native.fcm_body(message, FCM_TOKEN)["message"]["android"]["notification"]["channel_id"]
            == "scout_mail"
        )
    assert 'MAIL_TAG_PREFIX = "mail-";' in java and 'mailThreadPrefix = "mail-"' in swift
    config = (mobile / "capacitor.config.ts").read_text(encoding="utf-8")
    assert f"APP_ID = '{native.APP_ID}'" in config
    # The shell reads the app path from "link" in both payloads.
    assert "'link'" not in shell and ".link)" in shell
