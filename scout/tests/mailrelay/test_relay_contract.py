"""Checks of the relay contract (scout/contracts/mail-relay.json, work package M4).

The design rule (subsystem-mail.md, M4): "The relay maximum message size is recorded. The compose
limit is below it." These tests also keep the relay host and port equal in the contract, the
Stalwart plan, the host firewall script and the mock relay.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

from tests.mailrelay import mock_relay

SCOUT_ROOT = Path(__file__).resolve().parents[2]
CONTRACT = json.loads((SCOUT_ROOT / "contracts/mail-relay.json").read_text())
RELAY = CONTRACT["relay"]
COMPOSE = CONTRACT["compose"]

# Space for the text body, the headers and the headers that Stalwart and the relay add (estimate).
HEADROOM_BYTES = 256 * 1024


def _encoded(raw: int) -> int:
    """Return the size of RAW bytes after base64 with 76-character lines and CRLF."""
    b64 = 4 * math.ceil(raw / 3)
    return b64 + 2 * math.ceil(b64 / 76)


def test_compose_message_limit_is_below_the_relay_limit() -> None:
    assert COMPOSE["max_message_bytes"] < RELAY["max_message_bytes"]
    # Keep 1 MiB or more for headers that Stalwart and the relay add after the compose check.
    assert RELAY["max_message_bytes"] - COMPOSE["max_message_bytes"] >= 1024 * 1024


def test_attachment_limit_fits_in_the_compose_message_limit_after_base64() -> None:
    assert _encoded(COMPOSE["max_attachments_bytes"]) + HEADROOM_BYTES <= COMPOSE["max_message_bytes"]


def test_recipient_and_subject_limits_match_the_relay() -> None:
    assert COMPOSE["max_recipients"] <= RELAY["max_recipients"] == mock_relay.MAX_RECIPIENTS
    assert COMPOSE["max_subject_chars"] <= RELAY["max_subject_chars"]
    assert RELAY["max_message_bytes"] == mock_relay.MAX_MESSAGE_BYTES
    assert RELAY["auth_user"] == mock_relay.RELAY_USER


def test_relay_host_and_port_agree_in_the_plan_and_the_firewall() -> None:
    plan = (SCOUT_ROOT / "ops/mail/stalwart/plan.ndjson.tmpl").read_text()
    # The two credential values are JSON placeholders. apply-config.sh fills them.
    plan = plan.replace("@@RELAY_USER_JSON@@", "null").replace("@@RELAY_SECRET_JSON@@", "{}")
    route = next(json.loads(line) for line in plan.splitlines() if '"object":"MtaRoute"' in line)
    smarthost = route["value"]["route-relay"]
    assert smarthost["host"] == RELAY["host"]
    assert smarthost["port"] == RELAY["port"]
    assert smarthost["implicitTls"] is True
    assert smarthost["allowInvalidCerts"] is False
    egress = (SCOUT_ROOT / "ops/host/mail-egress.sh").read_text()
    assert re.search(rf'^RELAY_HOST="{re.escape(RELAY["host"])}"$', egress, re.M)
    assert re.search(rf"^RELAY_PORT={RELAY['port']}$", egress, re.M)
