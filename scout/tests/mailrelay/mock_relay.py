"""Mock of the Cloudflare Email Sending SMTP relay (work package M4). Test use only.

The mock copies the documented behavior of smtp.mx.cloudflare.net:465:

- Implicit TLS on connect. No STARTTLS.
- AUTH PLAIN or AUTH LOGIN. The user name must be the literal text "api_token".
  The password must equal the token in the environment variable that --token-env names.
- MAIL before AUTH gets "530 5.7.0". A bad AUTH gets "535 5.7.8".
- The MAIL FROM domain must be in --domain (or the null sender). Else "550 5.7.1".
- 50 recipients in each session. The 51st gets "452 4.5.3".
- A message above 25 MiB gets "552 5.3.4".
- The suppression check runs after DATA. A recipient whose local part starts with "suppressed"
  makes the full message fail with "550 5.1.1" (Cloudflare default: "Drop suppressed recipients" is off).
- A recipient whose local part starts with "softfail" gets "451 4.3.0" after DATA.

The mock never sends mail. It writes each event as one JSON line to <out>/events.ndjson and each
accepted message to <out>/<n>.eml.

Run: python -I mock_relay.py --cert C --key K --out DIR [--port 465] [--domain scoutguide.net]
"""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import os
import socket
import socketserver
import ssl
import sys
import threading
from pathlib import Path

RELAY_USER = "api_token"
MAX_RECIPIENTS = 50
MAX_MESSAGE_BYTES = 25 * 1024 * 1024


class RelayState:
    """Shared settings and the event log of one mock server."""

    def __init__(self, out: Path, token: str, domains: set[str]) -> None:
        self.out = out
        self.token = token
        self.domains = domains
        self.lock = threading.Lock()
        self.count = 0
        out.mkdir(parents=True, exist_ok=True)

    def event(self, **fields: object) -> None:
        with self.lock, (self.out / "events.ndjson").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(fields, sort_keys=True) + "\n")

    def save(self, data: bytes) -> str:
        with self.lock:
            self.count += 1
            name = f"{self.count}.eml"
        (self.out / name).write_bytes(data)
        return name


def _addr(arg: str) -> str:
    """Return the address inside <...> of a MAIL FROM or RCPT TO argument."""
    start, end = arg.find("<"), arg.find(">")
    if start < 0 or end < start:
        return ""
    return arg[start + 1 : end].strip()


def _check_plain(blob: str, token: str) -> bool:
    try:
        parts = base64.b64decode(blob, validate=True).split(b"\0")
    except (binascii.Error, ValueError):
        return False
    return len(parts) == 3 and parts[1] == RELAY_USER.encode() and parts[2] == token.encode()


class Session(socketserver.StreamRequestHandler):
    """One SMTP session over implicit TLS."""

    server: Server

    def setup(self) -> None:
        state = self.server.state
        raw: socket.socket = self.request
        raw.settimeout(60)
        try:
            self.request = self.server.tls.wrap_socket(raw, server_side=True)
        except (ssl.SSLError, OSError) as exc:
            state.event(event="tls_error", peer=self.client_address[0], detail=type(exc).__name__)
            self.tls_ok = False
            super().setup()
            return
        self.tls_ok = True
        state.event(event="connect", peer=self.client_address[0], tls=self.request.version())
        super().setup()

    def reply(self, line: str) -> None:
        self.wfile.write((line + "\r\n").encode())
        self.wfile.flush()

    def readline(self) -> str | None:
        line = self.rfile.readline(4096)
        if not line:
            return None
        return line.decode("utf-8", "replace").rstrip("\r\n")

    def handle(self) -> None:  # noqa: C901 - one SMTP state machine
        if not self.tls_ok:
            return
        state = self.server.state
        authed = False
        user = ""
        sender: str | None = None
        rcpts: list[str] = []
        self.reply("220 mock-relay ESMTP ready")
        while True:
            line = self.readline()
            if line is None:
                return
            verb, _, arg = line.partition(" ")
            verb = verb.upper()
            if verb in ("EHLO", "HELO"):
                state.event(event="ehlo", name=arg)
                self.reply("250-mock-relay")
                self.reply(f"250-SIZE {MAX_MESSAGE_BYTES}")
                self.reply("250-8BITMIME")
                self.reply("250-AUTH PLAIN LOGIN")
                self.reply("250 ENHANCEDSTATUSCODES")
            elif verb == "AUTH":
                mech, _, rest = arg.partition(" ")
                ok = False
                if mech.upper() == "PLAIN":
                    if not rest:
                        self.reply("334 ")
                        rest = self.readline() or ""
                    ok = _check_plain(rest.strip(), state.token)
                    user = RELAY_USER if ok else "?"
                elif mech.upper() == "LOGIN":
                    self.reply("334 VXNlcm5hbWU6")
                    u = self.readline() or ""
                    self.reply("334 UGFzc3dvcmQ6")
                    p = self.readline() or ""
                    try:
                        user = base64.b64decode(u).decode()
                        ok = user == RELAY_USER and base64.b64decode(p).decode() == state.token
                    except (binascii.Error, ValueError):
                        ok = False
                authed = ok
                state.event(event="auth_ok" if ok else "auth_fail", mech=mech.upper(), user=user)
                self.reply("235 2.7.0 Authentication succeeded" if ok else "535 5.7.8 Authentication failed")
            elif verb == "MAIL":
                if not authed:
                    self.reply("530 5.7.0 Authentication required")
                    continue
                addr = _addr(arg)
                domain = addr.rpartition("@")[2].lower()
                if addr and domain not in state.domains:
                    state.event(event="sender_denied", sender=addr)
                    self.reply("550 5.7.1 Sender domain is not onboarded")
                    continue
                sender, rcpts = addr, []
                self.reply("250 2.1.0 Ok")
            elif verb == "RCPT":
                if sender is None:
                    self.reply("503 5.5.1 Send MAIL first")
                elif len(rcpts) >= MAX_RECIPIENTS:
                    self.reply("452 4.5.3 Too many recipients")
                else:
                    rcpts.append(_addr(arg))
                    self.reply("250 2.1.5 Ok")
            elif verb == "DATA":
                if sender is None or not rcpts:
                    self.reply("503 5.5.1 Send MAIL and RCPT first")
                    continue
                self.reply("354 Send the message. End with <CRLF>.<CRLF>")
                data = self._read_data()
                if data is None:
                    return
                self._finish(sender, rcpts, data)
                sender, rcpts = None, []
            elif verb == "RSET":
                sender, rcpts = None, []
                self.reply("250 2.0.0 Ok")
            elif verb == "NOOP":
                self.reply("250 2.0.0 Ok")
            elif verb == "QUIT":
                self.reply("221 2.0.0 Bye")
                return
            else:
                self.reply("502 5.5.2 Command not implemented")

    def _read_data(self) -> bytes | None:
        chunks: list[bytes] = []
        while True:
            line = self.rfile.readline(1 << 20)
            if not line:
                return None
            if line in (b".\r\n", b".\n"):
                break
            if line.startswith(b".."):
                line = line[1:]
            chunks.append(line)
        return b"".join(chunks)

    def _finish(self, sender: str, rcpts: list[str], data: bytes) -> None:
        state = self.server.state
        locals_ = [r.partition("@")[0].lower() for r in rcpts]
        base = {"sender": sender, "rcpts": rcpts, "size": len(data)}
        if len(data) > MAX_MESSAGE_BYTES:
            state.event(event="rejected", reason="size", **base)
            self.reply("552 5.3.4 Message exceeds 25 MiB")
        elif any(p.startswith("suppressed") for p in locals_):
            state.event(event="rejected", reason="suppressed", **base)
            self.reply("550 5.1.1 Recipient is on the suppression list")
        elif any(p.startswith("softfail") for p in locals_):
            state.event(event="deferred", reason="softfail", **base)
            self.reply("451 4.3.0 Local error, try again later")
        else:
            name = state.save(data)
            state.event(event="message", file=name, **base)
            self.reply(f"250 2.0.0 Ok <mock-{name}@relay.test>")


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, addr: tuple[str, int], tls: ssl.SSLContext, state: RelayState) -> None:
        self.tls = tls
        self.state = state
        super().__init__(addr, Session)


def make_server(
    host: str, port: int, cert: str, key: str, out: Path, token: str, domains: set[str]
) -> Server:
    """Return a server that is bound but not started."""
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(cert, key)
    return Server((host, port), tls, RelayState(out, token, domains))


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Mock Cloudflare Email Sending relay. Test use only.")
    ap.add_argument("--host", default="0.0.0.0")  # noqa: S104 - container test address
    ap.add_argument("--port", type=int, default=465)
    ap.add_argument("--cert", required=True)
    ap.add_argument("--key", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--domain", action="append", default=[])
    ap.add_argument("--token-env", default="MOCK_RELAY_TOKEN")
    args = ap.parse_args(argv)
    token = os.environ.get(args.token_env, "")
    if not token:
        print(f"mock-relay: the variable {args.token_env} is empty. Set it.", file=sys.stderr)
        return 2
    domains = {d.lower() for d in (args.domain or ["scoutguide.net"])}
    server = make_server(args.host, args.port, args.cert, args.key, Path(args.out), token, domains)
    print(f"mock-relay: listen on {args.host}:{args.port}", file=sys.stderr, flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
