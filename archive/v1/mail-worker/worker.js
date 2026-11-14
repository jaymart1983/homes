/**
 * Scout mail Worker for iamjason.net.
 *  - email():  Cloudflare Email Routing delivers inbound mail here → parsed → stored in D1.
 *  - fetch():  a tiny password-gated inbox UI (list + read), served at mail.iamjason.net.
 * Bindings: DB (D1 "scout_mail"), INBOX_PW (secret_text).
 * No external deps; a compact MIME extractor pulls the readable text/plain|html part.
 */

export default {
  async email(message, env) {
    const subject = (message.headers.get("subject") || "(no subject)").slice(0, 500);
    let raw = "";
    try { raw = await new Response(message.raw).text(); } catch (_) {}
    const body = extractBody(raw).slice(0, 200000);
    await env.DB.prepare(
      `INSERT INTO messages (received_at, sender, recipient, subject, body, raw)
       VALUES (?,?,?,?,?,?)`
    ).bind(Date.now(), message.from || "", message.to || "", subject, body, raw.slice(0, 1000000)).run();
  },

  async fetch(req, env) {
    const url = new URL(req.url);

    if (req.method === "POST" && url.pathname === "/login") {
      const form = await req.formData();
      if ((form.get("pw") || "") === env.INBOX_PW) {
        return new Response("", { status: 302, headers: {
          "set-cookie": `mailpw=${encodeURIComponent(env.INBOX_PW)}; HttpOnly; Secure; SameSite=Lax; Path=/; Max-Age=2592000`,
          "location": "/",
        }});
      }
      return page(loginForm("Wrong password — try again."), 401);
    }
    if (url.pathname === "/logout") {
      return new Response("", { status: 302, headers: { "set-cookie": "mailpw=; Path=/; Max-Age=0", "location": "/" }});
    }
    if (!authed(req, env)) return page(loginForm());

    if (url.pathname === "/msg") {
      const id = parseInt(url.searchParams.get("id") || "0", 10);
      const row = await env.DB.prepare("SELECT * FROM messages WHERE id=?").bind(id).first();
      if (!row) return page(`<p class=hint>Message not found.</p><p><a href="/">← inbox</a></p>`, 404);
      await env.DB.prepare("UPDATE messages SET seen=1 WHERE id=?").bind(id).run();
      return page(msgView(row));
    }
    if (url.pathname === "/delete" && req.method === "POST") {
      const id = parseInt(url.searchParams.get("id") || "0", 10);
      await env.DB.prepare("DELETE FROM messages WHERE id=?").bind(id).run();
      return new Response("", { status: 302, headers: { location: "/" }});
    }

    const { results } = await env.DB.prepare(
      "SELECT id, received_at, sender, subject, seen FROM messages ORDER BY received_at DESC LIMIT 300"
    ).all();
    return page(inbox(results || []));
  },
};

// ---------- auth ----------
function authed(req, env) {
  const m = (req.headers.get("cookie") || "").match(/(?:^|;\s*)mailpw=([^;]+)/);
  return m && decodeURIComponent(m[1]) === env.INBOX_PW;
}

// ---------- views ----------
function page(body, status = 200) {
  return new Response(`<!doctype html><html><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>iamjason.net mail</title><style>
:root{--bg:#0b1220;--panel:#131c30;--line:#2a3654;--text:#eaf0fb;--muted:#9aa9c6;--accent:#3b82f6}
*{box-sizing:border-box}body{margin:0;font:15px/1.5 -apple-system,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--text)}
a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}
header{display:flex;align-items:center;gap:10px;padding:14px 18px;border-bottom:1px solid var(--line)}
header b{font-size:17px}.sp{flex:1}.main{max-width:860px;margin:0 auto;padding:16px 18px}
.row{display:block;padding:11px 13px;border:1px solid var(--line);border-radius:12px;background:var(--panel);margin-bottom:8px;color:var(--text)}
.row:hover{border-color:var(--accent);text-decoration:none}.row .s{font-weight:600}.row.unseen .s::before{content:"● ";color:var(--accent)}
.meta{color:var(--muted);font-size:12.5px;margin-top:2px}.hint{color:var(--muted)}
.msg{border:1px solid var(--line);border-radius:12px;background:var(--panel);padding:16px}
.msg pre{white-space:pre-wrap;word-break:break-word;font:13.5px/1.55 ui-monospace,Menlo,monospace;color:var(--text)}
input,button{font:inherit;border-radius:9px;border:1px solid var(--line);padding:9px 12px}
input{background:#0e1828;color:var(--text);min-width:14em}button{background:var(--accent);color:#fff;border-color:var(--accent);cursor:pointer}
button.ghost{background:var(--panel);color:var(--text)}.kv{color:var(--muted);font-size:13px}
</style></head><body>${body}</body></html>`,
    { status, headers: { "content-type": "text/html; charset=utf-8" } });
}

function loginForm(err) {
  return `<div class=main style="max-width:380px;margin-top:14vh">
    <header style="border:0;padding:0 0 14px"><b>📬 iamjason.net mail</b></header>
    ${err ? `<p style="color:#ef4444">${esc(err)}</p>` : ""}
    <form method=post action=/login>
      <input type=password name=pw placeholder="inbox password" autofocus>
      <button>Open inbox</button>
    </form></div>`;
}

function inbox(rows) {
  const list = rows.length ? rows.map(r => `<a class="row ${r.seen ? "" : "unseen"}" href="/msg?id=${r.id}">
      <div class=s>${esc(r.subject || "(no subject)")}</div>
      <div class=meta>${esc(r.sender || "")} · ${fmt(r.received_at)}</div></a>`).join("")
    : `<p class=hint>Inbox empty. Mail sent to your iamjason.net address will appear here.</p>`;
  return `<header><b>📬 Inbox</b><span class=sp></span><span class=kv>${rows.length} message(s)</span> · <a href=/logout>sign out</a></header>
    <div class=main>${list}</div>`;
}

function msgView(r) {
  return `<header><a href="/">← inbox</a><span class=sp></span>
      <form method=post action="/delete?id=${r.id}" onsubmit="return confirm('Delete this message?')"><button class=ghost>Delete</button></form></header>
    <div class=main><div class=msg>
      <div style="font-size:18px;font-weight:700">${esc(r.subject || "(no subject)")}</div>
      <div class=kv style="margin:6px 0 14px">From ${esc(r.sender || "")} → ${esc(r.recipient || "")}<br>${fmt(r.received_at)}</div>
      <pre>${esc(r.body || "(no readable text body — raw message stored)")}</pre>
    </div></div>`;
}

// ---------- helpers ----------
function esc(s) { return (s == null ? "" : String(s)).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }
function fmt(ms) { try { return new Date(ms).toISOString().replace("T", " ").slice(0, 16) + " UTC"; } catch (_) { return ""; } }

// Compact MIME extraction: find the first text/plain (fallback text/html) part and decode it.
function extractBody(raw) {
  if (!raw) return "";
  const sep = raw.indexOf("\r\n\r\n") >= 0 ? "\r\n\r\n" : "\n\n";
  const hi = raw.indexOf(sep);
  if (hi < 0) return raw;
  const headers = raw.slice(0, hi);
  const rest = raw.slice(hi + sep.length);
  const ct = (headers.match(/^content-type:\s*(.*)$/im) || [])[1] || "";
  const bnd = (ct.match(/boundary="?([^";]+)"?/i) || [])[1];
  if (/multipart\//i.test(ct) && bnd) {
    const parts = rest.split("--" + bnd);
    let htmlPart = "";
    for (const p of parts) {
      const ps = p.indexOf("\r\n\r\n") >= 0 ? "\r\n\r\n" : "\n\n";
      const pi = p.indexOf(ps); if (pi < 0) continue;
      const ph = p.slice(0, pi), pb = p.slice(pi + ps.length);
      const pct = (ph.match(/content-type:\s*(.*)/i) || [])[1] || "";
      const cte = (ph.match(/content-transfer-encoding:\s*(.*)/i) || [])[1] || "";
      if (/text\/plain/i.test(pct)) return decodePart(pb, cte);
      if (/text\/html/i.test(pct) && !htmlPart) htmlPart = stripHtml(decodePart(pb, cte));
    }
    if (htmlPart) return htmlPart;
    return rest;
  }
  const cte = (headers.match(/content-transfer-encoding:\s*(.*)/i) || [])[1] || "";
  const decoded = decodePart(rest, cte);
  return /text\/html/i.test(ct) ? stripHtml(decoded) : decoded;
}
function decodePart(s, cte) {
  s = s.trim();
  try {
    if (/base64/i.test(cte)) return new TextDecoder().decode(Uint8Array.from(atob(s.replace(/\s+/g, "")), c => c.charCodeAt(0)));
    if (/quoted-printable/i.test(cte)) return s.replace(/=\r?\n/g, "").replace(/=([0-9A-F]{2})/gi, (_, h) => String.fromCharCode(parseInt(h, 16)));
  } catch (_) {}
  return s;
}
function stripHtml(s) { return s.replace(/<style[\s\S]*?<\/style>/gi, "").replace(/<[^>]+>/g, " ").replace(/&nbsp;/g, " ").replace(/\s+\n/g, "\n").replace(/[ \t]{2,}/g, " ").trim(); }
