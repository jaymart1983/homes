"""Owner test kit E-13: check a capture summary against the hosts of PLAN.md section 6.1.

Input: the file summary.txt that "scout/ops/capture.sh summary" writes on the Unraid host.
The script sends no request. It reads the summary lines:
  out   <address> port <port>   <packets>
  dns   <name>                  <packets>

Rules:
  - A DNS question for a listing portal or a portal image host is a FAIL (E-13 and E-5).
  - A DNS question for a name that is not allowed in the phase is a CHECK.
  - An outside port that is not allowed in the phase is a CHECK.

Runbook: the gate runbooks in docs/rebuild/runbooks/tests/ (P0-09, P1-GATE, P3-GATE).
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from kit_common import CHECK, FAIL, INFO, PASS, KitError, Report, emit

from scout.egress.deny import is_egress_denied_host

# Allowed names for each phase (PLAN.md section 6.1). A name that starts with "*." allows each subdomain.
# Each phase also allows the names of the phases before it.
PHASE_HOSTS: dict[int, tuple[str, ...]] = {
    0: ("*.argotunnel.com", "*.cftunnel.com"),
    1: (
        "redfin.realtyapi.io",
        "img.scoutguide.net",
        "web.push.apple.com",
        "fcm.googleapis.com",
        "updates.push.services.mozilla.com",
    ),
    2: ("api.anthropic.com",),
    3: (
        "overturemaps-us-west-2.s3.us-west-2.amazonaws.com",
        "overpass-api.de",
        "apps.saltlakecounty.gov",
        "maps.slc.gov",
        "services.arcgis.com",
        "services1.arcgis.com",
        "services2.arcgis.com",
        "services5.arcgis.com",
        "services9.arcgis.com",
        "gis2.southjordanutah.gov",
        "gis.achdidaho.org",
        "gisp.itd.idaho.gov",
        "swidrdc.org",
        "www.udottraffic.utah.gov",
        "511.idaho.gov",
        "adacountyassessor.org",
        "www.fema.gov",
        "hazards.fema.gov",
        "app.ticketmaster.com",
        "geocoding.geo.census.gov",
    ),
    4: ("*.r2.cloudflarestorage.com", "smtp.mx.cloudflare.net"),
    6: ("api.push.apple.com", "oauth2.googleapis.com"),
}
PHASE_PORTS: dict[int, tuple[int, ...]] = {0: (53, 7844), 1: (443,), 4: (465,)}

OUT_RE = re.compile(r"^out\s+(\S+)\s+port\s+(\d+)\s+(\d+)")
DNS_RE = re.compile(r"^dns\s+(\S+)\s+(\d+)")


def allowed_hosts(phase: int, extra: list[str]) -> list[str]:
    hosts = [h for p, hs in PHASE_HOSTS.items() if p <= phase for h in hs]
    return hosts + [h.strip().lower() for h in extra if h.strip()]


def allowed_ports(phase: int) -> set[int]:
    return {port for p, ports in PHASE_PORTS.items() if p <= phase for port in ports}


def host_allowed(name: str, patterns: list[str]) -> bool:
    name = name.lower().rstrip(".")
    for pat in patterns:
        if pat.startswith("*."):
            if name == pat[2:] or name.endswith(pat[1:]):
                return True
        elif name == pat:
            return True
    return False


def check(summary: str, phase: int, extra: list[str]) -> Report:
    rep = Report(f"E-13 capture check, phase {phase}")
    hosts = allowed_hosts(phase, extra)
    ports = allowed_ports(phase)
    outs: list[tuple[str, int, int]] = []
    names: list[tuple[str, int]] = []
    for line in summary.splitlines():
        m = OUT_RE.match(line.strip())
        if m:
            outs.append((m.group(1), int(m.group(2)), int(m.group(3))))
            continue
        m = DNS_RE.match(line.strip())
        if m:
            names.append((m.group(1).rstrip("."), int(m.group(2))))
    if not outs and not names:
        raise KitError("The summary has no 'out' line and no 'dns' line. Use the summary.txt of capture.sh.")
    for name, count in sorted(names):
        if is_egress_denied_host(name):
            rep.add(
                f"dns {name}", FAIL, count, "A portal name left a Scout bridge. Disable all providers. Alert."
            )
        elif not host_allowed(name, hosts):
            rep.add(
                f"dns {name}", CHECK, count, "The name is not on the list of this phase. Find the sender."
            )
    for addr, port, count in sorted(outs):
        if port not in ports:
            rep.add(f"out {addr} port {port}", CHECK, count, "The port is not allowed in this phase.")
    rep.add("Outside addresses", INFO, len({a for a, _, _ in outs}))
    rep.add("DNS names", INFO, len(names))
    if not names:
        rep.notes.append(
            "The capture has no DNS question. Docker can resolve names outside the bridge. "
            "Compare the hosts in jobs.request_log (E-6) instead."
        )
    if rep.verdict == PASS:
        rep.add("Result", PASS, "", "Only allowed names and ports left the Scout bridges.")
    return rep


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("summary", type=Path)
    parser.add_argument("--phase", type=int, choices=sorted({0, 1, 2, 3, 4, 5, 6}), required=True)
    parser.add_argument("--extra-host", action="append", default=[], help="One more allowed name. Repeat it.")
    parser.add_argument("--hosts-file", type=Path, help="A file with one more allowed name on each line.")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    try:
        if not args.summary.is_file():
            raise KitError(f"The file {args.summary} does not exist.")
        extra = list(args.extra_host)
        if args.hosts_file:
            extra += [
                ln.strip() for ln in args.hosts_file.read_text(encoding="utf-8").splitlines() if ln.strip()
            ]
        return emit(check(args.summary.read_text(encoding="utf-8"), args.phase, extra), args.out)
    except KitError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
