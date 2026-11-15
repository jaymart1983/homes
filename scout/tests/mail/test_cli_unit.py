"""Unit tests of the key import command (scout.mail.cli, work package M5a). No database, no socket."""

from __future__ import annotations

import asyncio

import pytest

from scout.egress.mail_jmap import JmapTransport
from scout.mail.cli import KeyFileError, parse_key_file, parse_user_map, verify_keys
from scout.mail.jmap import JmapClient
from tests.mail.fake_jmap import API_URL, FakeJmap

KEYS = {s: f"API_m5a-cli-{s}-0123456789" for s in ("OWNER", "WIFE", "ALERTS", "SCOUT")}


def key_file(skip: str | None = None) -> str:
    lines = ["# JMAP API keys of the app container. Written by apply-config.sh. Do not edit."]
    for slot, key in KEYS.items():
        if slot == skip:
            continue
        lines += [f"MAIL_JMAP_KEY_{slot}={key}", f"MAIL_JMAP_ACCOUNT_{slot}=acc{slot.lower()}"]
    return "\n".join(lines) + "\n"


def test_parse_key_file() -> None:
    slots = parse_key_file(key_file())
    assert sorted(slots) == ["alerts", "owner", "scout", "wife"]
    assert slots["owner"].account_id == "accowner"
    assert slots["owner"].key == KEYS["OWNER"]
    assert KEYS["OWNER"] not in repr(slots["owner"])


def test_parse_key_file_errors_hold_no_key() -> None:
    with pytest.raises(KeyFileError, match="wife"):
        parse_key_file(key_file(skip="WIFE"))
    with pytest.raises(KeyFileError) as info:
        parse_key_file(key_file() + f"MAIL_JMAP_KEY_OTHER={KEYS['OWNER']}\n")
    assert KEYS["OWNER"] not in str(info.value)
    with pytest.raises(KeyFileError) as info:
        parse_key_file(f"garbage {KEYS['OWNER']}\n")
    assert KEYS["OWNER"] not in str(info.value)
    with pytest.raises(KeyFileError):
        parse_key_file(key_file().replace("MAIL_JMAP_ACCOUNT_SCOUT=accscout", "MAIL_JMAP_ACCOUNT_SCOUT=a/b"))


def test_parse_user_map() -> None:
    assert parse_user_map(["owner=Jason", "wife=pat"]) == {"owner": "jason", "wife": "pat"}
    for bad in (["owner=jason"], ["owner=jason", "alerts=pat"], ["owner=x", "wife=x"], ["owner", "wife=y"]):
        with pytest.raises(KeyFileError):
            parse_user_map(bad)


def test_verify_keys_fills_the_address_and_finds_a_bad_key() -> None:
    fake = FakeJmap()
    for slot, key in KEYS.items():
        fake.add_account(f"acc{slot.lower()}", f"{slot.lower()}@scoutguide.net", key)
    client = JmapClient(JmapTransport(API_URL, transport=fake.transport()))
    slots = parse_key_file(key_file())
    assert asyncio.run(verify_keys(client, slots)) == []
    assert slots["wife"].address == "wife@scoutguide.net"

    slots = parse_key_file(key_file().replace(KEYS["WIFE"], "API_m5a-wrong-key-0123456789"))
    problems = asyncio.run(verify_keys(client, slots))
    assert len(problems) == 1 and "wife" in problems[0]
    assert "API_m5a-wrong-key" not in problems[0]
