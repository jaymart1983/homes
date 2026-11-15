"""Print the hostile mail set as mail API answers (work package M6). e2e/mail-html.spec.ts reads the output.

The script runs the real backend sanitizer (scout.mail.sanitize) on each file of scout/tests/mail/hostile
and on the newsletter sample. It sends no request.
Run: uv run --project .. --locked python e2e/hostile_dump.py (from scout/web).
"""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scout.api.content import mail_image_url  # noqa: E402
from scout.mail.sanitize import InlineImage, sanitize_html  # noqa: E402
from tests.mail.fake_m6 import NEWSLETTER, FakeJmapM6, hostile_files  # noqa: E402

KEY = bytes(range(32))
ORIGIN = "https://img.scoutguide.net"


def signer(target: str) -> str | None:
    return mail_image_url(KEY, target, 4102444800, ORIGIN)


def main() -> None:
    fake = FakeJmapM6()
    fake.add_account("acc", "owner@scoutguide.net", "API_e2e-hostile-0123456789")
    out = []
    for path in [*hostile_files(), NEWSLETTER]:
        item = fake.add_eml("acc", path.read_bytes())
        inline = {}
        for part in item["attachments"]:
            if part["cid"]:
                data = fake.accounts["acc"].blobs[part["blobId"]][0]
                inline[part["cid"].lower()] = InlineImage(part["type"], data)
        views = {}
        for mode, sign in (("blocked", None), ("shown", signer)):
            res = sanitize_html(item["_html"] or "", inline=inline, signer=sign)
            views[mode] = {
                "html": res.html,
                "css": res.css,
                "blocked": res.blocked_images,
                "proxied": res.proxied_images,
            }
        out.append(
            {
                "name": path.stem,
                "subject": item["subject"],
                "from": item["from"],
                "message_id": item["messageId"],
                "attachments": [
                    {"part_id": p["partId"], "name": p["name"], "type": p["type"], "size": p["size"]}
                    for p in item["attachments"]
                    if p["disposition"] == "attachment"
                ],
                "views": views,
            }
        )
    png = base64.b64encode(fake.accounts["acc"].blobs[item["attachments"][0]["blobId"]][0]).decode()
    json.dump({"messages": out, "png": png}, sys.stdout)


if __name__ == "__main__":
    main()
