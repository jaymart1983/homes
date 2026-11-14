"""In-app email client backend.

Receiving: Cloudflare Email Routing delivers inbound mail to the `scout-mail`
Worker, which stores it in a D1 (SQLite) table `messages`. We read that table
over Cloudflare's D1 HTTP API (no direct DB access needed — the app is reachable
but D1 is Cloudflare-side).

Sending: via Resend (https://resend.com) using an API key from the encrypted
secret store (`resend`). Sent mail is mirrored into the same D1 table with
direction='out' so it shows in a Sent view. Sending needs the user to add a
Resend key + verify scoutguide.net there; until then send returns a clear error.
"""
from __future__ import annotations

import os
import time

import httpx

_CF = "https://api.cloudflare.com/client/v4"
_RESEND = "https://api.resend.com/emails"


def _cfg() -> dict:
    return {
        "token": os.environ.get("CF_API_TOKEN", ""),
        "account": os.environ.get("CF_ACCOUNT_ID", ""),
        "db": os.environ.get("CF_D1_DATABASE_ID", ""),
        "from": os.environ.get("MAIL_FROM", "jason@scoutguide.net"),
    }


def is_configured() -> bool:
    c = _cfg()
    return bool(c["token"] and c["account"] and c["db"])


async def _d1(sql: str, params: list | None = None) -> list[dict]:
    """Run one SQL statement against D1; return the result rows (list of dicts)."""
    c = _cfg()
    if not is_configured():
        raise RuntimeError("mail store not configured (CF_API_TOKEN / CF_ACCOUNT_ID / CF_D1_DATABASE_ID)")
    url = f"{_CF}/accounts/{c['account']}/d1/database/{c['db']}/query"
    async with httpx.AsyncClient(timeout=20) as cli:
        r = await cli.post(url, headers={"authorization": f"Bearer {c['token']}"},
                           json={"sql": sql, "params": params or []})
    j = r.json()
    if not j.get("success"):
        raise RuntimeError(f"D1 error: {j.get('errors')}")
    res = j["result"][0]
    return res.get("results", []) or []


# ---------- folders ----------
SYSTEM_FOLDERS = ["inbox", "junk", "trash", "sent"]


def _norm_folder(name: str) -> str:
    return (name or "inbox").strip().lower()


async def list_folders() -> dict:
    """Return system folders (with unread/total counts) + custom folders."""
    await classify_unfiled()
    counts = {}
    for r in await _d1("SELECT folder, COUNT(*) n, SUM(CASE WHEN seen=0 THEN 1 ELSE 0 END) unread "
                       "FROM messages GROUP BY folder"):
        counts[r["folder"] or "inbox"] = {"total": r["n"], "unread": r["unread"] or 0}
    custom = [r["name"] for r in await _d1("SELECT name FROM folders ORDER BY name")]
    return {"system": SYSTEM_FOLDERS, "custom": custom,
            "counts": {f: counts.get(f, {"total": 0, "unread": 0})
                       for f in SYSTEM_FOLDERS + custom}}


async def create_folder(name: str) -> None:
    name = _norm_folder(name)
    if not name or name in SYSTEM_FOLDERS:
        raise ValueError("invalid folder name")
    if not all(c.isalnum() or c in " -_" for c in name) or len(name) > 40:
        raise ValueError("folder names: letters/numbers/space/-/_ , ≤40 chars")
    await _d1("INSERT OR IGNORE INTO folders (name, created_at) VALUES (?,?)",
              [name, int(time.time() * 1000)])


async def delete_folder(name: str) -> None:
    name = _norm_folder(name)
    if name in SYSTEM_FOLDERS:
        raise ValueError("cannot delete a system folder")
    # move any messages back to inbox, then drop the folder
    await _d1("UPDATE messages SET folder='inbox' WHERE folder=?", [name])
    await _d1("DELETE FROM folders WHERE name=?", [name])


async def move_message(mid: int, folder: str) -> None:
    await _d1("UPDATE messages SET folder=? WHERE id=?", [_norm_folder(folder), int(mid)])


# ---------- spam classification (ingress filing) ----------
def _spam_classify(subject: str, raw: str) -> tuple[float, str]:
    """Score a message from Cloudflare's Authentication-Results (SPF/DKIM/DMARC) + light
    heuristics. Returns (score, folder). Conservative: only clear fails land in Junk."""
    import email
    import re
    from email import policy
    ar = ""
    try:
        ar = (email.message_from_string(raw or "", policy=policy.default)
              .get("Authentication-Results") or "").lower()
    except Exception:
        ar = (raw or "").lower()

    def verdict(k):
        m = re.search(k + r"=(\w+)", ar)
        return m.group(1) if m else ""

    dmarc, spf, dkim = verdict("dmarc"), verdict("spf"), verdict("dkim")
    score = 0.0
    if dmarc == "fail":
        score += 3
    elif dmarc in ("", "none"):
        score += 1
    if spf == "fail":
        score += 2
    elif spf == "softfail":
        score += 1
    if dkim == "fail":
        score += 1
    if re.search(r"(?i)\b(viagra|forex|lottery|crypto\s*giveaway|sexy\s*singles|enlarge|nigerian\s*prince)\b",
                 subject or ""):
        score += 3
    return score, ("junk" if score >= 3 else "inbox")


def _strip_tags(html: str) -> str:
    import re
    t = re.sub(r"(?is)<(script|style|head)[^>]*>.*?</\1>", " ", html or "")
    t = re.sub(r"(?s)<[^>]+>", " ", t)
    t = (t.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<")
           .replace("&gt;", ">").replace("&#39;", "'").replace("&quot;", '"'))
    return t


def _name_from_addr(name: str, addr: str) -> str:
    import re
    name = (name or "").strip().strip('"').strip()
    if name:
        return name[:80]
    addr = (addr or "").strip()
    local = addr.split("@")[0]
    # random-id local parts (SES/Resend bounce addresses) → use the brand domain instead
    if local and len(local) <= 40 and not re.fullmatch(r"[0-9a-fA-F._-]{16,}", local):
        return local
    parts = addr.split("@")[-1].split(".")
    if len(parts) >= 2:
        return parts[-2]
    return addr[:40] or "(unknown)"


def _display_name(row: dict, raw: str) -> str:
    import email
    import email.utils
    from email import policy
    if (row.get("direction") or "in") == "out":
        return _name_from_addr("", row.get("recipient") or "")
    nm, addr = "", row.get("sender") or ""
    try:
        msg = email.message_from_string(raw or "", policy=policy.default)
        nm, parsed_addr = email.utils.parseaddr(msg.get("From") or "")
        addr = parsed_addr or addr
    except Exception:
        pass
    return _name_from_addr(nm, addr)


def _looks_like_mime(t: str) -> bool:
    import re
    low = t.lower()
    return (bool(re.match(r"^[-=_]{2,}", t)) or "mimepart" in low
            or low.startswith(("content-", "--", "this is a multi")))


def _snippet(body: str, raw: str) -> str:
    """Prefer the robustly-parsed plain/HTML text from raw; fall back to the stored body.
    Skip candidates that are MIME boundary/header noise (some bodies were mis-extracted)."""
    import re
    cands = []
    if raw:
        p = _parse_raw(raw)
        if p.get("text"):
            cands.append(p["text"])
        if p.get("html"):
            cands.append(_strip_tags(p["html"]))
    if body:
        cands.append(body)
    for c in cands:
        t = re.sub(r"\s+", " ", c or "").strip()
        if t and not _looks_like_mime(t):
            return t[:140]
    return ""


async def classify_unfiled() -> None:
    """File + enrich newly-received messages. Cheap: only rows missing folder or from_name."""
    rows = await _d1(
        "SELECT id, subject, sender, recipient, direction, raw, body, folder, from_name, snippet "
        "FROM messages WHERE folder IS NULL OR from_name IS NULL OR snippet IS NULL LIMIT 100")
    for r in rows:
        raw = r.get("raw") or ""
        updates = {}
        if not r.get("folder"):
            score, folder = _spam_classify(r.get("subject") or "", raw)
            updates["folder"] = folder
            updates["spam_score"] = score
        if r.get("from_name") is None:
            updates["from_name"] = _display_name(r, raw)
        if r.get("snippet") is None:
            updates["snippet"] = _snippet(r.get("body") or "", raw)
        if updates:
            cols = ", ".join(f"{k}=?" for k in updates)
            await _d1(f"UPDATE messages SET {cols} WHERE id=?", list(updates.values()) + [r["id"]])


# ---------- list / read ----------
async def list_messages(folder: str = "inbox", limit: int = 300) -> list[dict]:
    await classify_unfiled()
    folder = _norm_folder(folder)
    rows = await _d1(
        "SELECT id, received_at, sender, recipient, subject, seen, direction, folder, spam_score, "
        "from_name, snippet FROM messages WHERE folder=? ORDER BY received_at DESC LIMIT ?",
        [folder, int(limit)],
    )
    return rows


def _parse_raw(raw: str) -> dict:
    """Extract an HTML part, a plain-text part, and the header block from a raw MIME message."""
    import email
    from email import policy
    out = {"html": "", "text": "", "headers": ""}
    if not raw:
        return out
    try:
        msg = email.message_from_string(raw, policy=policy.default)
    except Exception:
        return out
    out["headers"] = "\n".join(f"{k}: {v}" for k, v in msg.items())
    try:
        hp = msg.get_body(preferencelist=("html",))
        if hp is not None:
            out["html"] = hp.get_content()
    except Exception:
        pass
    try:
        tp = msg.get_body(preferencelist=("plain",))
        if tp is not None:
            out["text"] = tp.get_content()
    except Exception:
        pass
    return out


def _sanitize_html(html: str) -> str:
    """Best-effort: strip <script>/<iframe>/event handlers. Final render is a sandboxed iframe."""
    import re
    html = re.sub(r"(?is)<script.*?</script>", "", html)
    html = re.sub(r"(?is)<iframe.*?</iframe>", "", html)
    html = re.sub(r'(?i)\son\w+\s*=\s*"[^"]*"', "", html)
    html = re.sub(r"(?i)\son\w+\s*=\s*'[^']*'", "", html)
    return html


async def get_message(mid: int) -> dict | None:
    rows = await _d1("SELECT * FROM messages WHERE id=?", [int(mid)])
    if not rows:
        return None
    row = rows[0]
    if not row.get("seen"):
        await _d1("UPDATE messages SET seen=1 WHERE id=?", [int(mid)])
        row["seen"] = 1
    parsed = _parse_raw(row.get("raw") or "")
    row["html"] = _sanitize_html(parsed["html"]) if parsed["html"] else ""
    row["headers"] = parsed["headers"]
    if not (row.get("body") or "").strip() and parsed["text"]:
        row["body"] = parsed["text"]
    row.pop("raw", None)  # don't ship the full raw blob to the client by default
    return row


async def message_headers(mid: int) -> str:
    rows = await _d1("SELECT raw FROM messages WHERE id=?", [int(mid)])
    if not rows:
        return ""
    return _parse_raw(rows[0].get("raw") or "")["headers"]


async def delete_message(mid: int, hard: bool = False) -> None:
    if hard:
        await _d1("DELETE FROM messages WHERE id=?", [int(mid)])
    else:
        # soft delete → Trash (hard-delete only when already in Trash)
        rows = await _d1("SELECT folder FROM messages WHERE id=?", [int(mid)])
        cur = (rows[0]["folder"] if rows else "inbox") or "inbox"
        if cur == "trash":
            await _d1("DELETE FROM messages WHERE id=?", [int(mid)])
        else:
            await _d1("UPDATE messages SET folder='trash' WHERE id=?", [int(mid)])


async def empty_trash() -> None:
    await _d1("DELETE FROM messages WHERE folder='trash'")


async def unread_count() -> int:
    rows = await _d1("SELECT COUNT(*) AS n FROM messages WHERE seen=0 AND folder='inbox'")
    return int(rows[0]["n"]) if rows else 0


# ---------- send (self-hosted, DKIM-signed, direct-to-MX over STARTTLS) ----------
def _dkim_cfg() -> dict:
    return {
        "b64": os.environ.get("DKIM_PRIVATE_KEY_B64", ""),
        "selector": os.environ.get("DKIM_SELECTOR", "scout"),
        "domain": os.environ.get("DKIM_DOMAIN", "scoutguide.net"),
    }


def dkim_configured() -> bool:
    return bool(_dkim_cfg()["b64"])


async def _resend_key() -> str | None:
    from . import secrets as _secrets  # lazy import avoids package init-order issues
    return await _secrets.get_secret("resend")


async def can_send() -> bool:
    return bool(await _resend_key()) or dkim_configured()


async def send_method() -> str:
    # Prefer the Resend relay (clean sending IP) when a key is present; otherwise
    # fall back to self-hosted DKIM direct-to-MX.
    if await _resend_key():
        return "resend (relay)"
    return "self-hosted (DKIM)" if dkim_configured() else "none"


def _build_signed(to: str, subject: str, body: str):
    """Build a MIME message and prepend a DKIM-Signature header. Returns (raw_bytes, msgid)."""
    import base64
    import email.utils
    from email.message import EmailMessage

    cfg = _dkim_cfg()
    sender = _cfg()["from"]
    msg = EmailMessage()
    msg["From"] = sender if "<" in sender else f"Scout Guide <{sender}>"
    msg["To"] = to
    msg["Subject"] = subject or ""
    msg["Date"] = email.utils.formatdate(localtime=False)
    msgid = email.utils.make_msgid(domain=cfg["domain"])
    msg["Message-ID"] = msgid
    msg.set_content(body or "")
    raw = msg.as_bytes()
    if cfg["b64"]:
        import dkim
        priv = base64.b64decode(cfg["b64"])
        sig = dkim.sign(raw, cfg["selector"].encode(), cfg["domain"].encode(), priv,
                        include_headers=[b"From", b"To", b"Subject", b"Date", b"Message-ID"])
        raw = sig + raw
    return raw, msgid


def _deliver(to: str, raw: bytes, envelope_from: str) -> str:
    """Look up the recipient domain's MX and deliver over SMTP+STARTTLS. Returns the MX used."""
    import smtplib
    import ssl

    import dns.resolver

    domain = to.rsplit("@", 1)[-1]
    answers = dns.resolver.resolve(domain, "MX")
    hosts = [str(r.exchange).rstrip(".") for r in sorted(answers, key=lambda r: r.preference)]
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # opportunistic TLS; many MX present self/relay certs
    last = None
    for host in hosts:
        try:
            with smtplib.SMTP(host, 25, timeout=30) as s:
                s.ehlo(_dkim_cfg()["domain"])
                if s.has_extn("starttls"):
                    s.starttls(context=ctx)
                    s.ehlo(_dkim_cfg()["domain"])
                s.sendmail(envelope_from, [to], raw)
            return host
        except Exception as e:  # noqa: BLE001
            last = e
            continue
    raise RuntimeError(f"all MX delivery attempts failed for {domain}: {last}")


async def send_mail(to: str, subject: str, body: str) -> dict:
    import asyncio

    sender = _cfg()["from"]
    bare = sender.split("<")[-1].strip(">") if "<" in sender else sender
    from_hdr = sender if "<" in sender else f"Scout Guide <{sender}>"
    result = {}

    key = await _resend_key()
    if key:
        # Relay via Resend → egresses Resend's reputable IPs (home IP stays private).
        async with httpx.AsyncClient(timeout=25) as cli:
            r = await cli.post(_RESEND, headers={"authorization": f"Bearer {key}"},
                               json={"from": from_hdr, "to": [to], "subject": subject, "text": body})
        if r.status_code >= 300:
            raise RuntimeError(f"resend_error {r.status_code}: {r.text[:300]}")
        result = {"ok": True, "via": "resend (relay)", "id": (r.json() or {}).get("id")}
    elif dkim_configured():
        raw, msgid = await asyncio.to_thread(_build_signed, to, subject, body)
        try:
            host = await asyncio.to_thread(_deliver, to, raw, bare)
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(f"smtp_send_failed: {e}")
        result = {"ok": True, "via": "self-hosted DKIM", "mx": host, "message_id": msgid}
    else:
        raise RuntimeError("no_sender")

    # mirror into D1 so it shows in Sent (best-effort)
    try:
        await _d1(
            "INSERT INTO messages (received_at, sender, recipient, subject, body, raw, seen, direction, folder) "
            "VALUES (?,?,?,?,?,?,1,'out','sent')",
            [int(time.time() * 1000), bare, to, subject, body, ""],
        )
    except Exception:
        pass
    return result
