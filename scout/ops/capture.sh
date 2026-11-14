#!/usr/bin/env bash
# Packet capture on the Scout bridges (check E-13, PLAN.md section 6.3). The owner runs it on the Unraid host.
#
# Usage:
#   capture.sh start [seconds]   Start a capture on each bridge of the project scoutv2. Default: 86400 (24 hours).
#   capture.sh status            Show if the capture runs.
#   capture.sh stop              Stop the capture before the time ends.
#   capture.sh summary [folder]  Summarize the newest capture folder, or the given folder.
#
# The capture runs in one container (nicolaka/netshoot, pinned by digest) with the host network,
# so it can read the bridge interfaces. It filters on the Scout bridges only. Plex and the other
# containers on the server use other bridges, so their traffic is not in the capture.
# tcpdump keeps the first 192 bytes of each packet: the headers and the DNS questions, not the content.
#
# The summary lists each outside address with its port and packet count, and each DNS question.
# Expected in phase 0: Cloudflare Tunnel addresses on port 7844 and DNS (port 53) only.
# The summary marks each other outside port with "CHECK".
set -euo pipefail
SCRIPT_NAME="capture"
# shellcheck source=lib/common.sh
source "$(dirname "$0")/lib/common.sh"
load_host_env

NETSHOOT_IMAGE="nicolaka/netshoot:v0.16@sha256:b09d9b21381f47a79b3cbcb30da25266dc17186ea00ae65e99fdc51396f48e70"
CTR="scout-capture-${SCOUT_COMPOSE_PROJECT}"

bridges() {
  # Print "bridge subnet" for each network of the project.
  local net bridge subnet
  for net in $(docker network ls -q --filter "label=com.docker.compose.project=$SCOUT_COMPOSE_PROJECT"); do
    bridge="$(docker network inspect -f '{{index .Options "com.docker.network.bridge.name"}}' "$net")"
    [[ -z "$bridge" || "$bridge" == "<no value>" ]] && bridge="br-${net:0:12}"
    subnet="$(docker network inspect -f '{{range .IPAM.Config}}{{.Subnet}} {{end}}' "$net" | awk '{print $1}')"
    printf '%s %s\n' "$bridge" "$subnet"
  done
}

cmd_start() {
  local seconds="${1:-86400}" out stamp list script=""
  [[ "$seconds" =~ ^[0-9]+$ ]] || die "Give the duration in seconds."
  docker ps -q --filter "name=^${CTR}$" | grep -q . && die "A capture runs already. Use: capture.sh stop"
  list="$(bridges)"
  [[ -n "$list" ]] || die "The project $SCOUT_COMPOSE_PROJECT has no network. Start the stack first."
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  out="$SCOUT_CAPTURE_DIR/$stamp"
  mkdir -p "$out"
  printf '%s\n' "$list" >"$out/bridges.txt"
  while read -r bridge _; do
    script+="timeout $seconds tcpdump -i $bridge -n -s 192 -U -w /cap/$bridge.pcap 2>/cap/$bridge.log & "
  done <<<"$list"
  script+="wait"
  docker rm -f "$CTR" >/dev/null 2>&1 || true
  docker run -d --name "$CTR" --network host --cap-drop ALL --cap-add NET_RAW --cap-add NET_ADMIN \
    -v "$out:/cap" "$NETSHOOT_IMAGE" sh -c "$script" >/dev/null
  log "The capture runs for $seconds seconds on: $(awk '{print $1}' <<<"$list" | tr '\n' ' ')"
  log "Files: $out. Run 'capture.sh summary' after the end."
}

cmd_status() {
  if docker ps -q --filter "name=^${CTR}$" | grep -q .; then
    log "The capture runs. Started: $(docker inspect -f '{{.State.StartedAt}}' "$CTR")."
  else
    log "No capture runs."
  fi
}

cmd_stop() {
  docker rm -f "$CTR" >/dev/null 2>&1 && log "The capture stopped." || log "No capture runs."
}

cmd_summary() {
  local dir="${1:-}" f
  if [[ -z "$dir" ]]; then
    dir="$(find "$SCOUT_CAPTURE_DIR" -mindepth 1 -maxdepth 1 -type d | sort | tail -1)"
  fi
  [[ -d "$dir" ]] || die "No capture folder found."
  docker ps -q --filter "name=^${CTR}$" | grep -q . && log "Note: the capture still runs. The summary is partial."
  {
    echo "# Capture summary for $dir"
    echo "# Bridges and subnets:"
    sed 's/^/#   /' "$dir/bridges.txt"
    echo
    for f in "$dir"/*.pcap; do
      [[ -s "$f" ]] || continue
      echo "## $(basename "$f" .pcap)"
      docker run --rm --network none -v "$dir:/cap:ro" "$NETSHOOT_IMAGE" \
        tcpdump -nn -q -r "/cap/$(basename "$f")" 2>/dev/null |
        awk '
          # Private, link-local and multicast addresses do not leave the server.
          function priv(ip) { return ip ~ /^(10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.|127\.|169\.254\.|22[4-9]\.|23[0-9]\.|255\.|f[cd]|fe80|ff0)/ }
          / IP6? / {
            for (i = 1; i <= NF; i++) if ($i == ">") { src = $(i-1); dst = $(i+1); break }
            sub(/:$/, "", dst)
            n = split(dst, d, "."); port = d[n]; host = dst; sub("\\." port "$", "", host)
            m = split(src, s, "."); sport = s[m]; shost = src; sub("\\." sport "$", "", shost)
            if (!priv(host)) out[host " port " port]++
            else if (!priv(shost)) inb[shost " port " sport]++
          }
          /A\? |AAAA\? / { for (i = 1; i <= NF; i++) if ($i ~ /\?$/) q[$(i+1)]++ }
          END {
            for (k in out) { split(k, p, " port "); flag = (p[2] == 7844 || p[2] == 53) ? "" : "  CHECK"; printf "out   %-45s %8d%s\n", k, out[k], flag }
            for (k in inb) printf "reply %-45s %8d\n", k, inb[k]
            for (k in q) printf "dns   %-45s %8d\n", k, q[k]
          }' | sort
      echo
    done
  } >"$dir/summary.txt"
  cat "$dir/summary.txt"
  if grep -q 'CHECK' "$dir/summary.txt"; then
    log "The summary has outside ports other than 7844 and 53. Compare each one with PLAN.md section 6.1."
    return 1
  fi
  log "Only Tunnel (port 7844) and DNS (port 53) traffic leaves the Scout bridges."
}

case "${1:-}" in
  start) cmd_start "${2:-}" ;;
  status) cmd_status ;;
  stop) cmd_stop ;;
  summary) cmd_summary "${2:-}" ;;
  *) die "Use: capture.sh start [seconds] | status | stop | summary [folder]" ;;
esac
