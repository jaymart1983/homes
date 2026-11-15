"""Service checks for the compose screen (work package M7b), with the fake JMAP server.

Covered checks of subsystem-mail.md M7b, at the service level:
- An attachment at the compose limit is stored with an equal SHA-256, and the draft with it can be sent.
  The design names 18 MiB. The relay contract of M4 gives 17 MiB (17,825,792 bytes), so the test uses
  the contract limit. One more byte gets a clear error.
- The compose screen saves the draft again and again. The last save is the one message that leaves.
- A delete in Trash removes the message.
The browser part of each check is in scout/web/e2e/compose.spec.ts.
"""

from __future__ import annotations

import hashlib
import os

import pytest

from scout.mail import compose
from scout.mail.compose import AttachmentRef, ComposeTooLarge
from scout.mail.service import MailNotFound
from tests.mail.test_compose import World, run


@pytest.fixture
def w() -> World:
    return World()


def test_an_attachment_at_the_limit_is_stored_with_an_equal_sha_256_and_can_be_sent(w: World) -> None:
    data = os.urandom(compose.MAX_ATTACHMENTS_BYTES)
    want = hashlib.sha256(data).hexdigest()
    up = run(w.svc.upload(w.a, data, "video/mp4"))
    assert up["size"] == compose.MAX_ATTACHMENTS_BYTES
    stored, type_ = w.acc.blobs[up["blob_id"]]
    assert hashlib.sha256(stored).hexdigest() == want
    assert type_ == "video/mp4"
    res = w.save(attachments=(AttachmentRef(up["blob_id"], "house-video.mp4", "video/mp4"),))
    assert res["attachments_bytes"] == compose.MAX_ATTACHMENTS_BYTES
    assert res["size"] <= compose.MAX_MESSAGE_BYTES
    got = run(w.svc.get_draft(w.a, res["draft_id"]))
    # The stored part has its own blob ID. The save returns it, and the bytes are equal.
    part = got["attachments"][0]
    assert part["blob_id"] != up["blob_id"]
    assert res["attachments"] == [
        {
            "blob_id": part["blob_id"],
            "name": "house-video.mp4",
            "type": "video/mp4",
            "size": compose.MAX_ATTACHMENTS_BYTES,
        }
    ]
    assert hashlib.sha256(w.acc.blobs[part["blob_id"]][0]).hexdigest() == want
    sent = run(w.svc.send(w.a, res["draft_id"]))
    assert sent == {"status": "sent", "duplicate": False, "email_id": res["draft_id"]}
    assert len(w.acc.submissions) == 1


def test_one_byte_above_the_limit_gets_a_clear_error(w: World) -> None:
    first = run(w.svc.upload(w.a, b"x" * compose.MAX_ATTACHMENTS_BYTES, "application/zip"))
    second = run(w.svc.upload(w.a, b"y", "text/plain"))
    with pytest.raises(ComposeTooLarge, match="17 MiB"):
        w.save(
            attachments=(
                AttachmentRef(first["blob_id"], "a.zip", "application/zip"),
                AttachmentRef(second["blob_id"], "b.txt", "text/plain"),
            )
        )
    # The refused draft is not stored.
    assert [e for e in w.acc.emails.values() if w.box("drafts") in e["mailboxIds"]] == []


def test_the_last_of_many_saves_is_the_one_message_that_leaves(w: World) -> None:
    draft_id = None
    for n in range(5):
        draft_id = w.save(replace_id=draft_id, body=f"Text {n}")["draft_id"]
    drafts = [e for e in w.acc.emails.values() if w.box("drafts") in e["mailboxIds"]]
    assert [e["id"] for e in drafts] == [draft_id]
    first, second = run(w.svc.send(w.a, draft_id)), run(w.svc.send(w.a, draft_id))
    assert (first["duplicate"], second["duplicate"]) == (False, True)
    assert len(w.acc.submissions) == 1
    assert w.box("sent") in w.acc.emails[draft_id]["mailboxIds"]


def _refs(saved: dict) -> tuple[AttachmentRef, ...]:
    """The attachment list of the next save, as the compose screen builds it from a save answer."""
    return tuple(AttachmentRef(a["blob_id"], a["name"], a["type"]) for a in saved["attachments"])


def test_a_draft_keeps_its_attachments_when_the_server_removes_each_blob_with_no_message(w: World) -> None:
    # Flow: upload, save, load again, save two times, send. The mail server removes the upload blobs
    # and the part blobs of each removed draft (RFC 8620 section 6).
    data_a, data_b = os.urandom(5000), os.urandom(700)
    up_a = run(w.svc.upload(w.a, data_a, "application/pdf"))
    up_b = run(w.svc.upload(w.a, data_b, "text/plain"))
    first = w.save(
        attachments=(
            AttachmentRef(up_a["blob_id"], "plan.pdf", "application/pdf"),
            AttachmentRef(up_b["blob_id"], "notes.txt", "text/plain"),
        )
    )
    assert [a["name"] for a in first["attachments"]] == ["plan.pdf", "notes.txt"]
    assert [a["size"] for a in first["attachments"]] == [5000, 700]
    w.fake.expire_uploads("accA")
    # The page loads the draft again.
    loaded = run(w.svc.get_draft(w.a, first["draft_id"]))
    assert loaded["attachments"] == first["attachments"]
    second = w.save(replace_id=first["draft_id"], body="Change 1.", attachments=_refs(loaded))
    third = w.save(replace_id=second["draft_id"], body="Change 2.", attachments=_refs(second))
    # The send step saves one more time.
    last = w.save(replace_id=third["draft_id"], body="Change 3.", attachments=_refs(third))
    ids = [a["blob_id"] for a in last["attachments"]]
    assert sorted(w.acc.blobs) == sorted(ids)
    assert [w.acc.blobs[i][0] for i in ids] == [data_a, data_b]
    assert run(w.svc.send(w.a, last["draft_id"]))["duplicate"] is False
    assert len(w.acc.submissions) == 1


def test_a_blob_id_of_an_earlier_save_does_not_exist_after_the_next_save(w: World) -> None:
    # This is the fault that the returned attachment list prevents.
    up = run(w.svc.upload(w.a, b"file", "text/plain"))
    first = w.save(attachments=(AttachmentRef(up["blob_id"], "a.txt", "text/plain"),))
    second = w.save(replace_id=first["draft_id"], attachments=_refs(first))
    with pytest.raises(compose.ComposeInvalid, match="Upload the file again"):
        w.save(replace_id=second["draft_id"], attachments=_refs(first))
    # The refused save keeps the stored draft and its file.
    assert second["draft_id"] in w.acc.emails
    w.fake.expire_uploads("accA")
    with pytest.raises(compose.ComposeInvalid, match="Upload the file again"):
        w.save(
            replace_id=second["draft_id"],
            attachments=(AttachmentRef(up["blob_id"], "a.txt", "text/plain"),),
        )
    assert run(w.svc.get_draft(w.a, second["draft_id"]))["attachments"] == second["attachments"]


def test_a_delete_in_trash_removes_the_message_and_a_delete_in_another_folder_does_not(w: World) -> None:
    mail = w.fake.add_email("accA", "Old", "Text.")
    with pytest.raises(MailNotFound):
        run(w.svc.destroy_trashed(w.a, mail["id"]))
    assert mail["id"] in w.acc.emails
    mail["mailboxIds"] = {w.box("trash"): True}
    assert run(w.svc.destroy_trashed(w.a, mail["id"])) == {"deleted": [mail["id"]]}
    assert mail["id"] not in w.acc.emails
