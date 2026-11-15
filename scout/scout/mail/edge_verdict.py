"""The edge verdict of an inbound message (work package M3, design subsystem-mail.md 5.2 and 5.4).

Cloudflare Email Routing checks SPF, DKIM and DMARC before the Email Worker stores the message. It writes
the results into an Authentication-Results header at the top of the raw message. The ingest job reads that
header, writes the result into one X-Scout-Edge header and delivers the message. The mail server files
the message from that header (scout/ops/mail/stalwart/README.md, "Contract for the ingest job").

Rules:
1. Only the first Authentication-Results header counts. Its service identifier must be mx.cloudflare.net.
   Each other case gives the verdict "none". A second header from the sender changes nothing.
2. The job removes each X-Scout-Edge and X-Scout-R2-Key header of the sender. Then it adds exactly one of
   each at the top. No other byte of the message changes, so the DKIM signature stays valid.
   The header block ends only at an empty line after LF (LF LF or CRLF CRLF). A single CR is a line end
   for the search, but it does not end the header block. Thus a sender cannot hide a forged header
   behind CR CR LF or behind CRLF CR.
3. A message to the alerts address gets alert=allowed only when the From domain is in
   ops.mail_alert_sender and the Cloudflare result is dmarc=pass. Each other message to that address
   gets alert=quarantine. A message to another address gets alert=none.

This module opens no connection and reads no database. It works on bytes. It does not decode the body.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from email.utils import getaddresses

TRUSTED_SERVICE = "mx.cloudflare.net"
EDGE_HEADER = "X-Scout-Edge"
KEY_HEADER = "X-Scout-R2-Key"
# Headers that only the ingest job can write. Lower case.
OWN_HEADERS = frozenset({EDGE_HEADER.lower(), KEY_HEADER.lower()})
# Results of RFC 8601. Each other word becomes "none".
RESULTS = frozenset({"pass", "fail", "softfail", "neutral", "none", "temperror", "permerror", "policy"})
ALERT_VALUES = ("none", "allowed", "quarantine")
MESSAGE_ID_MAX = 998

_LINE_END_RE = re.compile(rb"\r\n|\n|\r")
# A line that a parser can read as one of the two headers of the ingest job.
_OWN_LINE_RE = re.compile(rb"[ \t]*X-Scout-(?:Edge|R2-Key)[ \t]*:", re.I)
_RESINFO_RE = re.compile(r"^([a-z0-9-]+)(?:\s*/\s*[0-9]+)?\s*=\s*([a-z]+)(.*)$", re.I | re.S)
_PROP_RE = re.compile(r"([a-z0-9-]+\.[a-z0-9_-]+)\s*=\s*(\"[^\"]*\"|[^\s;]+)", re.I)
_DOMAIN_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


@dataclass(frozen=True)
class HeaderField:
    """One header field of the raw message. start and end are byte offsets, with the line end."""

    name: str
    value: bytes
    start: int
    end: int

    def text(self) -> str:
        """Return the value as text with no line breaks. Each byte maps to one character."""
        return _LINE_END_RE.sub(b"", self.value).decode("latin-1").strip()


def scan_headers(raw: bytes) -> tuple[list[HeaderField], int]:
    """Return the header fields and the offset of the first byte after the header block.

    A line ends at CRLF, at LF or at a single CR, because a mail server can accept each form.
    The header block ends only at an empty line after LF: the line end before the empty line has LF, and
    the line end of the empty line has LF (LF LF or CRLF CRLF). An empty line that a single CR makes does
    not end the block, because a parser that ignores a single CR continues to read headers after it.
    A line that starts with a space or a tab continues the field before it. A line with no colon is not
    a field. The scan continues after such a line, so a sender cannot hide a header behind a bad line.
    """
    fields: list[HeaderField] = []
    pos = 0
    size = len(raw)
    current: tuple[str, int, int] | None = None  # name, value start, field start
    end_of_current = 0
    # True when the line end before the current line has LF. The start of the message counts as LF.
    after_lf = True

    def close() -> None:
        if current is not None:
            fields.append(
                HeaderField(current[0], raw[current[1] : end_of_current], current[2], end_of_current)
            )

    while pos < size:
        match = _LINE_END_RE.search(raw, pos)
        line_end = match.start() if match else size
        next_pos = match.end() if match else size
        has_lf = match is not None and match.group().endswith(b"\n")
        line = raw[pos:line_end]
        if not line:
            close()
            current = None
            if after_lf and has_lf:
                return fields, next_pos
        elif line[:1] in (b" ", b"\t"):
            if current is not None:
                end_of_current = next_pos
        else:
            close()
            current = None
            colon = line.find(b":")
            if colon > 0:
                name = line[:colon].strip(b" \t").decode("latin-1").lower()
                current = (name, pos + colon + 1, pos)
                end_of_current = next_pos
        after_lf = has_lf
        pos = next_pos
    close()
    return fields, size


def strip_own_headers(raw: bytes) -> bytes:
    """Return the message with no X-Scout-Edge and no X-Scout-R2-Key header. No other byte changes.

    The function reads each line up to the strict end of the header block (scan_headers). It removes
    each line that starts with one of the two names, also after spaces or tabs, with its continuation
    lines. Thus a line that one parser reads as a continuation and another parser reads as a header
    is removed too.
    """
    _, block_end = scan_headers(raw)
    parts: list[bytes] = []
    keep_from = 0
    pos = 0
    dropping = False
    while pos < block_end:
        match = _LINE_END_RE.search(raw, pos, block_end)
        line_end = match.start() if match else block_end
        next_pos = match.end() if match else block_end
        line = raw[pos:line_end]
        if _OWN_LINE_RE.match(line):
            dropping = True
        elif not (dropping and line[:1] in (b" ", b"\t")):
            dropping = False
        if dropping:
            if match is not None and not match.group().endswith(b"\n"):
                # The line ends at a single CR. Remove the complete line end (CR ... CR LF), so that
                # no empty line stays where the header was.
                while next_pos < block_end and raw[next_pos : next_pos + 1] == b"\r":
                    next_pos += 1
                if next_pos < block_end and raw[next_pos : next_pos + 1] == b"\n":
                    next_pos += 1
            parts.append(raw[keep_from:pos])
            keep_from = next_pos
        pos = next_pos
    if keep_from == 0:
        return raw
    parts.append(raw[keep_from:])
    return b"".join(parts)


# Authentication-Results ----------------------------------------------------------------------------


def _strip_comments(text: str) -> str:
    """Remove each comment in parentheses (RFC 5322 CFWS). Text in a quoted string stays."""
    out: list[str] = []
    depth = 0
    quoted = False
    escape = False
    for ch in text:
        if escape:
            escape = False
            if depth == 0:
                out.append(ch)
            continue
        if ch == "\\":
            escape = True
            if depth == 0:
                out.append(ch)
            continue
        if depth == 0 and ch == '"':
            quoted = not quoted
            out.append(ch)
        elif not quoted and ch == "(":
            depth += 1
        elif not quoted and ch == ")" and depth > 0:
            depth -= 1
            if depth == 0:
                out.append(" ")
        elif depth == 0:
            out.append(ch)
    return "".join(out)


def _split_parts(text: str) -> list[str]:
    """Split at each semicolon that is not in a quoted string."""
    parts: list[str] = []
    buf: list[str] = []
    quoted = False
    for ch in text:
        if ch == '"':
            quoted = not quoted
        if ch == ";" and not quoted:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    return parts


@dataclass(frozen=True)
class MethodResult:
    """One result of an Authentication-Results header, for example dkim=pass header.d=example.org."""

    method: str
    result: str
    props: dict[str, str]


def parse_authentication_results(value: str) -> tuple[str, list[MethodResult]]:
    """Return the service identifier and the method results of one header value."""
    parts = _split_parts(_strip_comments(value))
    head = parts[0].split()
    service = head[0].strip('"').lower() if head else ""
    results: list[MethodResult] = []
    for part in parts[1:]:
        match = _RESINFO_RE.match(part.strip())
        if match is None:
            continue
        result = match.group(2).lower()
        props = {k.lower(): v.strip('"').lower() for k, v in _PROP_RE.findall(match.group(3))}
        results.append(MethodResult(match.group(1).lower(), result if result in RESULTS else "none", props))
    return service, results


@dataclass(frozen=True)
class EdgeVerdict:
    """The Cloudflare results of one message. trusted is False when no Cloudflare header is first."""

    trusted: bool
    spf: str = "none"
    dkim: str = "none"
    dmarc: str = "none"
    dmarc_from: str | None = None

    def header_value(self, alert: str) -> str:
        """Return the value of the X-Scout-Edge header."""
        if alert not in ALERT_VALUES:
            raise ValueError("The alert value is not valid.")
        if not self.trusted:
            return f"verdict=none; alert={alert}"
        return f"spf={self.spf}; dkim={self.dkim}; dmarc={self.dmarc}; alert={alert}"


NO_VERDICT = EdgeVerdict(trusted=False)


def _pick_spf(results: Sequence[MethodResult]) -> str:
    spf = [r for r in results if r.method == "spf"]
    if not spf:
        return "none"
    # Cloudflare can write one result for the HELO name and one for the envelope sender.
    # The envelope sender result is the SPF result of the message.
    for item in spf:
        if "smtp.mailfrom" in item.props:
            return item.result
    return spf[0].result


def _pick_dkim(results: Sequence[MethodResult]) -> str:
    dkim = [r.result for r in results if r.method == "dkim"]
    if not dkim:
        return "none"
    return "pass" if "pass" in dkim else dkim[0]


def _pick_dmarc(results: Sequence[MethodResult]) -> tuple[str, str | None]:
    dmarc = [r for r in results if r.method == "dmarc"]
    if not dmarc:
        return "none", None
    # More than one result: each one must be "pass". Else the first result that is not "pass" counts.
    for item in dmarc:
        if item.result != "pass":
            return item.result, None
    return "pass", dmarc[0].props.get("header.from")


def read_verdict(fields: Iterable[HeaderField]) -> EdgeVerdict:
    """Return the verdict from the first Authentication-Results header of the message."""
    first = next((f for f in fields if f.name == "authentication-results"), None)
    if first is None:
        return NO_VERDICT
    service, results = parse_authentication_results(first.text())
    if service != TRUSTED_SERVICE:
        return NO_VERDICT
    dmarc, dmarc_from = _pick_dmarc(results)
    return EdgeVerdict(
        trusted=True, spf=_pick_spf(results), dkim=_pick_dkim(results), dmarc=dmarc, dmarc_from=dmarc_from
    )


# Addresses -----------------------------------------------------------------------------------------


def normalize_address(value: str) -> str | None:
    """Return the address in lower case with no +tag. Return None when the value is not an address.

    This is the rule of the Email Worker (scout/ops/cloudflare/mail-edge/src/edge.ts, normalizeAddress).
    """
    text = value.strip()
    if text.startswith("<") and text.endswith(">"):
        text = text[1:-1].strip()
    local, at, domain = text.rpartition("@")
    if not at or not local or not domain:
        return None
    local = local.split("+", 1)[0].lower()
    domain = domain.lower()
    if not local or re.search(r"\s", local) or re.search(r"[\s@]", domain):
        return None
    return f"{local}@{domain}"


def from_domain(fields: Iterable[HeaderField]) -> str | None:
    """Return the domain of the From header address. Return None when the header is not one plain address.

    The function is strict, because the result decides if an alert is trusted. It returns None for
    no From header, two From headers, two addresses, a group, or a domain that is not a host name.
    """
    values = [f.text() for f in fields if f.name == "from"]
    if len(values) != 1:
        return None
    value = values[0]
    if value.count("<") > 1 or value.count(">") > 1:
        return None
    try:
        pairs = getaddresses([value])
    except (TypeError, ValueError):
        return None
    addresses = [addr for _, addr in pairs if addr]
    if len(pairs) != 1 or len(addresses) != 1 or addresses[0].count("@") != 1:
        return None
    domain = addresses[0].rpartition("@")[2].lower().rstrip(".")
    return domain if _DOMAIN_RE.fullmatch(domain) else None


def _is_same_or_subdomain(domain: str, parent: str) -> bool:
    return domain == parent or domain.endswith("." + parent)


def alert_value(
    *,
    to_alerts: bool,
    verdict: EdgeVerdict,
    sender_domain: str | None,
    allowed: Iterable[tuple[str, bool]],
) -> str:
    """Return the alert value of the X-Scout-Edge header.

    allowed: (domain, match_subdomains) rows of ops.mail_alert_sender.
    """
    if not to_alerts:
        return "none"
    if not verdict.trusted or verdict.dmarc != "pass" or sender_domain is None:
        return "quarantine"
    # Cloudflare can name the domain that it checked (header.from). The From domain that this module
    # read must be that domain or below it. A difference means the two parsers read different addresses.
    if verdict.dmarc_from and not (
        _is_same_or_subdomain(sender_domain, verdict.dmarc_from)
        or _is_same_or_subdomain(verdict.dmarc_from, sender_domain)
    ):
        return "quarantine"
    for domain, with_subdomains in allowed:
        domain = domain.strip().lower().rstrip(".")
        if not domain:
            continue
        if sender_domain == domain or (with_subdomains and sender_domain.endswith("." + domain)):
            return "allowed"
    return "quarantine"


def message_id(fields: Iterable[HeaderField]) -> str | None:
    """Return the value of the first Message-ID header with no control character, or None."""
    for item in fields:
        if item.name == "message-id":
            text = _CONTROL_RE.sub("", item.text()).strip()
            return text[:MESSAGE_ID_MAX] or None
    return None


# Stamp ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Stamped:
    """The message for delivery and the values that the ingest row keeps."""

    data: bytes
    verdict: EdgeVerdict
    edge_value: str
    alert: str
    message_id: str | None


def stamp(
    raw: bytes,
    *,
    r2_key: str,
    to_alerts: bool,
    allowed: Iterable[tuple[str, bool]] = (),
) -> Stamped:
    """Return the message with one new X-Scout-Edge header and one new X-Scout-R2-Key header at the top."""
    if not re.fullmatch(r"[A-Za-z0-9/._-]{1,200}", r2_key):
        raise ValueError("The R2 key has a character that a header cannot hold.")
    fields, _ = scan_headers(raw)
    verdict = read_verdict(fields)
    alert = alert_value(
        to_alerts=to_alerts, verdict=verdict, sender_domain=from_domain(fields), allowed=allowed
    )
    edge_value = verdict.header_value(alert)
    top = f"{EDGE_HEADER}: {edge_value}\r\n{KEY_HEADER}: {r2_key}\r\n".encode("ascii")
    return Stamped(
        data=top + strip_own_headers(raw),
        verdict=verdict,
        edge_value=edge_value,
        alert=alert,
        message_id=message_id(fields),
    )
