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


# Portal image URL across two chat.delta pieces (review finding of CH-3) ----------------------------------

_SPLIT_TEXTS = [
    "See https://ssl.cdn-redfin.com/photo/92/bigphoto/123/456_0.jpg now.",
    "Photo: //photos.zillowstatic.com/fp/abc-cc_ft_768.webp, and more",
    "Here www.zillow.com/photos/77/a.png!",
    "Look at ap.rdcpix.com/1a2b/c3d4e-m0xd-w480_h360.jpg and stop",
]


def _client_text(pieces: list[str]) -> str:
    """Return the text that a client shows: the scrubbed pieces, joined in order."""
    from scout.api.events import scrub_piece

    shown = []
    for index, piece in enumerate(pieces):
        shown.append(scrub_piece(ev.last_word("".join(pieces[:index])), piece))
    return "".join(shown)


@pytest.mark.parametrize("text", _SPLIT_TEXTS)
def test_a_portal_image_url_split_in_two_pieces_never_reaches_the_client(text: str) -> None:
    from scout.api.output_filter import portal_image_urls

    for cut in range(1, len(text)):
        shown = _client_text([text[:cut], text[cut:]])
        assert portal_image_urls(shown) == [], (cut, shown)


@pytest.mark.parametrize("text", _SPLIT_TEXTS)
def test_a_portal_image_url_split_in_three_pieces_never_reaches_the_client(text: str) -> None:
    from scout.api.output_filter import portal_image_urls

    for first in range(1, len(text) - 1):
        for second in range(first + 1, len(text)):
            shown = _client_text([text[:first], text[first:second], text[second:]])
            assert portal_image_urls(shown) == [], (first, second, shown)


def test_the_split_url_gives_the_replacement_and_keeps_the_rest() -> None:
    from scout.api.events import scrub_piece
    from scout.api.output_filter import REPLACEMENT

    before = "See https://ssl.cdn-re"
    out = scrub_piece(ev.last_word(before), "dfin.com/photo/1/2.jpg now.")
    assert out == REPLACEMENT + " now."


def test_text_with_no_portal_image_url_does_not_change() -> None:
    text = "Millcreek has a park. Page: https://www.redfin.com/UT/Salt-Lake-City/home/123 (plain text)."
    for cut in range(1, len(text)):
        assert _client_text([text[:cut], text[cut:]]) == text


def test_last_word() -> None:
    assert ev.last_word("") == ""
    assert ev.last_word("one two") == "two"
    assert ev.last_word("one two ") == ""
    assert ev.last_word("one\nhttps://ssl.cdn-re") == "https://ssl.cdn-re"
    assert ev.last_word("x" * 50) == "x" * 50
