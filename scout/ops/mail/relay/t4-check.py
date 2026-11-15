#!/usr/bin/env python3
"""T4 header check for the outbound relay (work package M4, subsystem-mail.md 5.5 and 6.4).

The owner sends one test message from Scout to Gmail, Outlook.com and iCloud. In each mail app, the
owner saves the raw message ("Show original", "View message source"). This script reads one raw
message and checks these rules:

  home-ip             No Received header has the home address. Required.
  dkim                The receiver reports dkim=pass for d=<domain> exactly. Required.
  dmarc               The receiver reports dmarc=pass for header.from=<domain>. Required.
  spf                 The SPF result and the mailfrom domain. For the record only.
  received-addresses  Each public address in the Received headers. For the record only.

The script reads only the Authentication-Results headers of the receiving server. A receiving server
adds its headers at the top, above each header that the sender side wrote. iCloud writes one header for
each method and puts other headers between them (X-ARC-Info, X-DMARC-Info). So the script reads each
Authentication-Results header above the first DKIM-Signature header. If the message has no DKIM-Signature
header, the script stops at the first From, Message-ID or Subject header. A sender can add a fake header
only below that line, and the script ignores it.

The script never prints the home address. It opens no network connection.

Usage:
  python3 -I t4-check.py MESSAGE.eml --home-ip 203.0.113.7 [--home-ip 2001:db8:aa::/48]
                         [--domain scoutguide.net]

Exit code 0: all required checks pass. Exit code 1: one or more required checks fail.
"""

from __future__ import annotations

import argparse
import email
import email.policy
import ipaddress
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Union

REQUIRED = ("home-ip", "dkim", "dmarc")
# With no DKIM-Signature header, the first of these headers ends the receiver headers.
_SENDER_HEADERS = ("from", "message-id", "subject")

_V4 = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])")
_V6 = re.compile(r"(?<![0-9A-Za-z:])((?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4})(?![0-9A-Za-z:])")


@dataclass(frozen=True)
class Result:
    check: str
    ok: bool
    detail: str


# typing.Union keeps the script valid on Python 3.9 (the python3 of macOS).
Network = Union[ipaddress.IPv4Network, ipaddress.IPv6Network]  # noqa: UP007
Address = Union[ipaddress.IPv4Address, ipaddress.IPv6Address]  # noqa: UP007


def _addresses(text: str) -> list[Address]:
    """Return each IP address literal in TEXT, in order, with no duplicate."""
    found: list[Address] = []
    # RFC 5321 writes an IPv6 literal as "[IPv6:2001:db8::1]". Remove the tag first.
    text = re.sub(r"IPv6:", " ", text, flags=re.I)
    for rx in (_V4, _V6):
        for m in rx.finditer(text):
            try:
                ip = ipaddress.ip_address(m.group(1))
            except ValueError:
                continue
            if ip not in found:
                found.append(ip)
    return found


def _top_auth_results(msg: email.message.Message) -> list[str]:
    """Return each Authentication-Results header of the receiving server, unfolded.

    The receiver headers are above the first header that the sender side wrote. That header is the
    first DKIM-Signature header. If the message has none, it is the first From, Message-ID or Subject
    header. Other headers (X-ARC-Info, Received, Received-SPF) do not end the search.
    """
    names = [name.lower() for name, _ in msg.items()]
    if "dkim-signature" in names:
        end = names.index("dkim-signature")
    else:
        end = min((i for i, name in enumerate(names) if name in _SENDER_HEADERS), default=len(names))
    return [
        " ".join(str(value).split())
        for name, value in msg.items()[:end]
        if name.lower() == "authentication-results"
    ]


def _methods(ar_values: list[str]) -> list[tuple[str, str, dict[str, str]]]:
    """Split Authentication-Results values into (method, result, properties) items."""
    out: list[tuple[str, str, dict[str, str]]] = []
    for value in ar_values:
        no_comments = re.sub(r"\([^()]*\)", " ", value)
        for part in no_comments.split(";"):
            m = re.match(r"\s*([a-z-]+)\s*=\s*([a-z]+)\b(.*)$", part.strip(), re.I)
            if not m:
                continue
            props = {
                k.lower(): v.strip().lower()
                for k, v in re.findall(r"([a-z]+\.[a-z-]+)=(\S+)", m.group(3), re.I)
            }
            out.append((m.group(1).lower(), m.group(2).lower(), props))
    return out


def _dkim_domain(props: dict[str, str]) -> str:
    if "header.d" in props:
        return props["header.d"]
    ident = props.get("header.i", "")
    return ident.rpartition("@")[2]


def check(raw: bytes, home: list[str], domain: str) -> list[Result]:
    """Check one raw message. HOME holds addresses or networks. Return one Result for each check."""
    domain = domain.lower()
    msg = email.message_from_bytes(raw, policy=email.policy.compat32)
    nets: list[Network] = [ipaddress.ip_network(h, strict=False) for h in home]
    results: list[Result] = []

    received = [" ".join(str(v).split()) for v in msg.get_all("Received", [])]
    hits = []
    public: list[str] = []
    for n, value in enumerate(received, start=1):
        for ip in _addresses(value):
            if any(ip in net for net in nets):
                hits.append(n)
            elif ip.is_global and str(ip) not in public:
                public.append(str(ip))
    if hits:
        where = ", ".join(f"Received header {n} (from the top)" for n in sorted(set(hits)))
        results.append(Result("home-ip", False, f"The home address is in {where}."))
    else:
        results.append(Result("home-ip", True, f"No home address in {len(received)} Received headers."))

    ar = _top_auth_results(msg)
    methods = _methods(ar)
    if not ar:
        results.append(Result("dkim", False, "The message has no Authentication-Results header."))
        results.append(Result("dmarc", False, "The message has no Authentication-Results header."))
    else:
        dkim = [(res, _dkim_domain(p)) for meth, res, p in methods if meth == "dkim"]
        good = [d for res, d in dkim if res == "pass" and d == domain]
        results.append(
            Result(
                "dkim",
                bool(good),
                "dkim results: " + (", ".join(f"{r} d={d or '?'}" for r, d in dkim) or "none") + ".",
            )
        )
        dmarc = [(res, p.get("header.from", "")) for meth, res, p in methods if meth == "dmarc"]
        good = [f for res, f in dmarc if res == "pass" and f == domain]
        results.append(
            Result(
                "dmarc",
                bool(good),
                "dmarc results: " + (", ".join(f"{r} from={f or '?'}" for r, f in dmarc) or "none") + ".",
            )
        )
    spf = [(res, p.get("smtp.mailfrom", "").rpartition("@")[2]) for meth, res, p in methods if meth == "spf"]
    results.append(
        Result(
            "spf",
            True,
            "spf results: " + (", ".join(f"{r} mailfrom={d or '?'}" for r, d in spf) or "none") + ".",
        )
    )
    results.append(
        Result(
            "received-addresses",
            True,
            f"Public addresses in Received headers: {', '.join(public) or 'none'}.",
        )
    )
    return results


def passed(report: list[Result]) -> bool:
    """Return True when each required check passes."""
    return all(r.ok for r in report if r.check in REQUIRED)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="T4 header check for one raw message.")
    ap.add_argument("message", type=Path, help="Raw message file (.eml)")
    ap.add_argument(
        "--home-ip",
        action="append",
        required=True,
        help="Home IPv4 address, or IPv6 prefix. Give it two times for IPv4 and IPv6.",
    )
    ap.add_argument("--domain", default="scoutguide.net")
    args = ap.parse_args(argv)
    try:
        for h in args.home_ip:
            ipaddress.ip_network(h, strict=False)
    except ValueError:
        ap.error("Each --home-ip must be an IP address or a network, for example 203.0.113.7.")
    report = check(args.message.read_bytes(), args.home_ip, args.domain)
    for r in report:
        kind = "required" if r.check in REQUIRED else "record"
        print(f"{'PASS' if r.ok else 'FAIL'}  {r.check:<19} ({kind})  {r.detail}")
    ok = passed(report)
    print("T4 result: PASS" if ok else "T4 result: FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
