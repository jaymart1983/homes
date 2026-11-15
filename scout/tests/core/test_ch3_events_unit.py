"""CH-3 unit tests of the pure event helpers (scout.core.chat.events). No database."""

from __future__ import annotations

import json

import pytest

from scout.core.chat import events as ev


@pytest.mark.parametrize(
    ("payload", "want"),
    [
        ('{"e": 12}', ("e", 12)),
        ('{"d":7}', ("d", 7)),
        ('{"e": 0}', None),
        ('{"e": -1}', None),
        ('{"e": "12"}', None),
        ('{"e": 1.5}', None),
        ('{"e": true}', None),
        ('{"e": 1, "d": 2}', None),
        ('{"x": 1}', None),
        ('{"event":"chat.delta","text":"evil"}', None),
        ("[1]", None),
        ("12", None),
        ("", None),
        ("not json", None),
        ('{"e": ' + "9" * 80 + "}", None),
    ],
)
def test_parse_payload_takes_one_id_only(payload: str, want: tuple[str, int] | None) -> None:
    assert ev.parse_payload(payload) == want


def test_split_text_keeps_each_character_and_the_byte_limit() -> None:
    text = "a" * 10 + "é" * 10 + "😀" * 10 + "\n" + "z" * 5
    pieces = ev.split_text(text, 7)
    assert "".join(pieces) == text
    assert all(0 < len(p.encode()) <= 7 for p in pieces)
    assert ev.split_text("", 7) == []
    assert ev.split_text("short") == ["short"]
    big = "x" * 16000
    assert [len(p) for p in ev.split_text(big)] == [4000, 4000, 4000, 4000]
    with pytest.raises(ValueError, match="4 or more"):
        ev.split_text("a", 3)


def test_check_payload_refuses_a_large_payload() -> None:
    assert ev.check_payload("x" * 7999) == "x" * 7999
    with pytest.raises(ValueError, match="too large"):
        ev.check_payload("x" * 8000)
    with pytest.raises(ValueError, match="too large"):
        ev.check_payload("é" * 4000)


def test_sse_frame_has_one_data_line() -> None:
    frame = ev.sse_frame("chat.message", {"text": "line 1\nline 2\r\n\ndata: forged\n\nevent: x"}, 41)
    text = frame.decode()
    assert text.endswith("\n\n")
    lines = text[:-2].split("\n")
    assert lines[0] == "event: chat.message"
    assert lines[1] == "id: 41"
    assert lines[2].startswith("data: ")
    assert len(lines) == 3
    assert "\r" not in text
    assert json.loads(lines[2][6:])["text"].startswith("line 1\nline 2")
    assert b"id:" not in ev.sse_frame("chat.delta", {"text": "a"})
    with pytest.raises(ValueError, match="line break"):
        ev.sse_frame("a\nb", {})


def test_sse_comment_is_one_line() -> None:
    assert ev.sse_comment("ping") == b": ping\n\n"
    assert ev.sse_comment("a\ndata: x") == b": a\n\n"


@pytest.mark.parametrize(
    ("value", "want"),
    [
        ("12", 12),
        (" 7 ", 7),
        ("0", 0),
        (None, None),
        ("", None),
        ("-1", None),
        ("1.5", None),
        ("abc", None),
        ("٣", None),
        ("9" * 19, None),
    ],
)
def test_parse_last_event_id(value: str | None, want: int | None) -> None:
    assert ev.parse_last_event_id(value) == want


def test_dedupe_keeps_the_last_event_of_each_record() -> None:
    def row(i: int, event: str, **kw: int) -> dict:
        return {
            "id": i,
            "event": event,
            "thread_id": 1,
            "message_id": None,
            "user_id": None,
            "note_id": None,
            **kw,
        }

    rows = [
        row(5, "chat.done", message_id=10),
        row(1, "chat.message", message_id=10),
        row(2, "chat.message", message_id=11),
        row(3, "chat.read", user_id=1, message_id=10),
        row(6, "chat.read", user_id=1, message_id=11),
        row(4, "chat.read", user_id=2, message_id=10),
        row(7, "plan.note", note_id=3),
        row(8, "plan.note", note_id=3),
        row(9, "chat.job", message_id=11),
    ]
    assert [r["id"] for r in ev.dedupe(rows)] == [4, 5, 6, 8, 9]


def test_design_values() -> None:
    assert ev.HEARTBEAT_S == 30
    assert ev.NOTIFY_MAX_BYTES < 8000
    assert ev.DELTA_MAX_BYTES <= 6000
    assert ev.CHANNEL == "scout_chat"
