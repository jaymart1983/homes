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
    assert got["attachments"][0]["blob_id"] == up["blob_id"]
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


def test_a_delete_in_trash_removes_the_message_and_a_delete_in_another_folder_does_not(w: World) -> None:
    mail = w.fake.add_email("accA", "Old", "Text.")
    with pytest.raises(MailNotFound):
        run(w.svc.destroy_trashed(w.a, mail["id"]))
    assert mail["id"] in w.acc.emails
    mail["mailboxIds"] = {w.box("trash"): True}
    assert run(w.svc.destroy_trashed(w.a, mail["id"])) == {"deleted": [mail["id"]]}
    assert mail["id"] not in w.acc.emails
