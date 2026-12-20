"""HTML pages of the OAuth authorize step: the consent page, the error page and the return page.

Rules:
- The server makes each page. The page has no script. Each value is HTML-escaped.
- The consent page shows the client name, the client kind, the redirect host and the full redirect URI.
- The consent page asks for the user name, the password and a TOTP code on each approval.
- The return page sends the browser to the client with a meta refresh and a link. The CSP rule
  "form-action 'self'" blocks a redirect after a form post to another origin. A meta refresh is
  a normal navigation, so the CSP rule does not apply to it.
"""

from __future__ import annotations

from collections.abc import Mapping
from html import escape
from urllib.parse import urlsplit

from scout.auth import oauth_config as cfg

KIND_LABELS = {
    "claude": "Claude (Anthropic)",
    "gemini": "Gemini (Google)",
    "mcp_other": "Other MCP client",
    "agent": "Scout agent",
}

SCOPE_TEXT = {
    cfg.SCOPE_READ: "Read Scout data: listings, areas, places, notes and reports.",
    cfg.SCOPE_WRITE: "Use the write tools of this Scout endpoint.",
}

_STYLE = """
:root { color-scheme: light dark; --bg: #f7f7f5; --fg: #1d1d1b; --muted: #5f5f5a; --card: #ffffff;
  --line: #d9d9d4; --accent: #1f5f8b; --warn-bg: #fff4d6; --warn-fg: #5c4400; --err: #a12622; }
@media (prefers-color-scheme: dark) { :root { --bg: #161615; --fg: #ededea; --muted: #a6a6a0;
  --card: #20201f; --line: #3a3a37; --accent: #7fb6e0; --warn-bg: #3a2f10; --warn-fg: #f3d98a;
  --err: #f08a84; } }
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--fg);
  font: 16px/1.45 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
main { max-width: 32rem; margin: 0 auto; padding: 24px 16px 48px; }
h1 { font-size: 1.35rem; margin: 0 0 12px; }
.card { background: var(--card); border: 1px solid var(--line); border-radius: 10px; padding: 16px;
  margin: 0 0 16px; }
.uri { font-family: ui-monospace, Menlo, monospace; font-size: .85rem; word-break: break-all;
  display: block; margin-top: 4px; }
.warn { background: var(--warn-bg); color: var(--warn-fg); border-radius: 8px; padding: 12px;
  margin: 0 0 16px; }
.err { color: var(--err); font-weight: 600; margin: 0 0 12px; }
.muted { color: var(--muted); font-size: .9rem; }
label { display: block; margin: 10px 0 4px; font-weight: 600; }
input[type=text], input[type=password] { width: 100%; padding: 10px; font-size: 1rem;
  border: 1px solid var(--line); border-radius: 8px; background: var(--bg); color: var(--fg); }
.scope { display: flex; gap: 10px; align-items: flex-start; margin: 8px 0; font-weight: 400; }
.scope input { margin-top: 4px; }
.buttons { display: flex; gap: 12px; margin-top: 18px; }
button, a.button { flex: 1; padding: 12px; font-size: 1rem; border-radius: 8px; border: 1px solid var(--line);
  background: var(--card); color: var(--fg); text-align: center; text-decoration: none; cursor: pointer; }
button.primary, a.button { background: var(--accent); color: #fff; border-color: var(--accent); }
"""


def _page(title: str, body: str, refresh_url: str | None = None) -> str:
    refresh = ""
    if refresh_url is not None:
        refresh = f'<meta http-equiv="refresh" content="0;url={escape(refresh_url, quote=True)}">'
    return (
        "<!doctype html>"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="robots" content="noindex">'
        f"{refresh}<title>{escape(title)}</title><style>{_STYLE}</style></head>"
        f"<body><main>{body}</main></body></html>"
    )


def error_page(message: str) -> str:
    """Return a page for an error that Scout must not send to the redirect URI."""
    body = (
        "<h1>Scout cannot connect this app</h1>"
        f'<div class="card"><p class="err">{escape(message)}</p>'
        '<p class="muted">Close this page. Start the connection again in the app.</p></div>'
    )
    return _page("Scout: connection error", body)


def return_page(client_name: str, url: str, approved: bool) -> str:
    """Return the page that sends the browser back to the client."""
    what = "You approved the connection." if approved else "You denied the connection."
    body = (
        f"<h1>{escape(what)}</h1>"
        f'<div class="card"><p>Scout sends you back to {escape(client_name)} now.</p>'
        f'<p><a class="button" href="{escape(url, quote=True)}">Return to {escape(client_name)}</a></p></div>'
    )
    return _page("Scout: return to the app", body, refresh_url=url)


def consent_page(
    *,
    client_name: str,
    client_kind: str,
    redirect_uri: str,
    new_redirect: bool,
    params: Mapping[str, str],
    requested: tuple[str, ...],
    username: str = "",
    error: str | None = None,
    pending: bool = False,
    offered: tuple[str, ...] = cfg.ALL_SCOPES,
    resource_name: str = "Scout Guide",
    signed_in_as: str | None = None,
    csrf_token: str | None = None,
) -> str:
    """Return the consent page. params holds the authorization request values for the hidden fields.

    offered holds the scopes that the requested resource permits. The page shows no box for another scope.
    When signed_in_as is set (Google OIDC session), password and TOTP fields are omitted and a hidden
    CSRF token is included instead.
    """
    hidden = "".join(
        f'<input type="hidden" name="{escape(name, quote=True)}" value="{escape(value, quote=True)}">'
        for name, value in params.items()
    )
    if csrf_token:
        hidden += f'<input type="hidden" name="csrf_token" value="{escape(csrf_token, quote=True)}">'
    note = ""
    if new_redirect:
        note = (
            '<p class="muted"><strong>New redirect URI.</strong> Scout adds it to this app at approval.</p>'
        )
    if pending:
        note += (
            '<p class="muted"><strong>New app.</strong> This app registered itself. It waits for an '
            "approval. Only a Scout admin can approve it. The approval of an admin also approves the app.</p>"
        )
    try:
        host = urlsplit(redirect_uri).hostname or redirect_uri
    except ValueError:
        host = redirect_uri
    write_checked = " checked" if cfg.SCOPE_WRITE in requested else ""
    write_box = ""
    if cfg.SCOPE_WRITE in offered:
        write_box = (
            f'<label class="scope"><input type="checkbox" name="grant_write" value="1"{write_checked}>'
            f"<span>{escape(SCOPE_TEXT[cfg.SCOPE_WRITE])}</span></label>"
        )
    err = f'<p class="err" role="alert">{escape(error)}</p>' if error else ""
    if signed_in_as:
        cred_block = f'<p class="muted">Signed in as <strong>{escape(signed_in_as)}</strong>.</p>'
    else:
        cred_block = f"""
  <label for="username">Scout user name</label>
  <input type="text" id="username" name="username" value="{escape(username, quote=True)}"
    autocomplete="username" autocapitalize="none" spellcheck="false" maxlength="64">
  <label for="password">Password</label>
  <input type="password" id="password" name="password" autocomplete="current-password" maxlength="1024">
  <label for="totp">TOTP code</label>
  <input type="text" id="totp" name="totp" inputmode="numeric" autocomplete="one-time-code" maxlength="10">"""
    body = f"""
<h1>Connect an AI app to Scout</h1>
<div class="card">
  <div><strong>App:</strong> {escape(client_name)}</div>
  <div class="muted">Kind: {escape(KIND_LABELS.get(client_kind, client_kind))}</div>
  <div><strong>Scout endpoint:</strong> {escape(resource_name)}</div>
  <div style="margin-top:10px">Sends the code to: <strong>{escape(host)}</strong></div>
  <div style="margin-top:6px"><strong>Redirect URI (full):</strong>
    <span class="uri">{escape(redirect_uri)}</span></div>
  {note}
</div>
<div class="warn">Approve only a connection that you started in an AI app a moment ago.
If you did not start it, select Deny.</div>
<form method="post" action="/authorize" class="card" autocomplete="off">
  {err}
  {hidden}
  <div><strong>Access</strong></div>
  <label class="scope"><input type="checkbox" checked disabled>
    <span>{escape(SCOPE_TEXT[cfg.SCOPE_READ])}</span></label>
  {write_box}
  {cred_block}
  <div class="buttons">
    <button type="submit" name="decision" value="deny">Deny</button>
    <button type="submit" name="decision" value="approve" class="primary">Approve</button>
  </div>
</form>
"""
    return _page("Scout: connect an AI app", body)
