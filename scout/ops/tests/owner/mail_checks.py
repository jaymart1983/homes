"""Owner test kit M-GATE: mail tests T2, T4 and T6 (subsystem-mail.md 5.5 with PLAN.md section 11).

The script sends no request and no message.

Commands:
  headers  T4. Read one saved message (.eml, "Show original" in Gmail). Check that no Received header
           has the home IP address, and that DKIM (d=scoutguide.net) and DMARC pass.
           Give the home IP address in the environment variable SCOUT_HOME_IP. The script never prints it.
  hashes   T2 and T6. Compare the SHA-256 of each file in the sent folder with the received folder.

Runbook: docs/rebuild/runbooks/tests/m-gate.md
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import os
import re
import sys
from email import policy
from email.parser import BytesParser
from pathlib import Path

from kit_common import FAIL, INFO, PASS, KitError, Report, emit

DOMAIN = "scoutguide.net"


def _auth_results(msg) -> list[str]:
    values = [str(v) for v in msg.get_all("Authentication-Results", [])]
    return [re.sub(r"\s+", " ", v) for v in values]


def check_headers(raw: bytes, home_ip: str) -> Report:
    try:
        ip = ipaddress.ip_address(home_ip.strip())
    except ValueError as exc:
        raise KitError("SCOUT_HOME_IP is not a valid IP address.") from exc
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    rep = Report("M-GATE T4: headers of one sent message")
    received = [str(v) for v in msg.get_all("Received", [])]
    if not received:
        raise KitError("The message has no Received header. Save the full original message.")
    ip_re = re.compile(r"(?<![0-9a-fA-F:.])" + re.escape(str(ip)) + r"(?![0-9a-fA-F:.])")
    hits = [n for n, v in enumerate(received, 1) if ip_re.search(v)]
    if hits:
        rep.add("Home IP in Received headers", FAIL, f"found in header {', '.join(map(str, hits))}")
    else:
        rep.add("Home IP in Received headers", PASS, f"not found in {len(received)} headers")
    results = " ".join(_auth_results(msg)).lower()
    dkim_ok = bool(
        re.search(r"dkim=pass[^;]*header\.(?:d|i)=@?(?:[a-z0-9-]+\.)*" + re.escape(DOMAIN), results)
    )
    dmarc_ok = "dmarc=pass" in results
    rep.add("DKIM d=scoutguide.net", PASS if dkim_ok else FAIL, "pass" if dkim_ok else "not pass")
    rep.add("DMARC", PASS if dmarc_ok else FAIL, "pass" if dmarc_ok else "not pass")
    rep.add("Relay", INFO, "Cloudflare Email Sending, smtp.mx.cloudflare.net:465 (PLAN.md section 11)")
    if hits:
        rep.notes.append(
            "Owner choice: accept the home IP in the headers (privacy effect only), or send through a Worker."
        )
    return rep


def _hashes(folder: Path) -> dict[str, str]:
    if not folder.is_dir():
        raise KitError(f"The folder {folder} does not exist.")
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.iterdir()) if p.is_file()
    }


def compare_hashes(sent: Path, received: Path) -> Report:
    a, b = _hashes(sent), _hashes(received)
    rep = Report("M-GATE attachment check (SHA-256)")
    if not a:
        raise KitError("The sent folder has no file.")
    lost = sorted(set(a) - set(b))
    damaged = sorted(n for n in set(a) & set(b) if a[n] != b[n])
    rep.add("Files sent", INFO, len(a))
    rep.add("Lost files", FAIL if lost else PASS, ", ".join(lost) or "0")
    rep.add("Damaged files", FAIL if damaged else PASS, ", ".join(damaged) or "0")
    return rep


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    h = sub.add_parser("headers")
    h.add_argument("eml", type=Path)
    h.add_argument("--out", type=Path)
    c = sub.add_parser("hashes")
    c.add_argument("sent", type=Path)
    c.add_argument("received", type=Path)
    c.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "headers":
            home_ip = os.environ.get("SCOUT_HOME_IP", "")
            if not home_ip:
                raise KitError("Set SCOUT_HOME_IP first. The script never prints the value.")
            if not args.eml.is_file():
                raise KitError(f"The file {args.eml} does not exist.")
            return emit(check_headers(args.eml.read_bytes(), home_ip), args.out)
        return emit(compare_hashes(args.sent, args.received), args.out)
    except KitError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
