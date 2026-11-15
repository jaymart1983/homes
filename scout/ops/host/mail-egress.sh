#!/usr/bin/env bash
# Host firewall rules for the mail container (work package M1, subsystem-mail.md sections 6.2 and 8).
#
# Usage (as root on the Unraid host):
#   mail-egress.sh                   Add or refresh the rules. Close the GitHub window.
#   mail-egress.sh --github-window   Add the rules and also allow TCP 443 to GitHub (first start of Stalwart only).
#   mail-egress.sh --remove          Remove all rules of this script.
#   mail-egress.sh --show            Print the rules of this script.
#
# Schedule: the Unraid User Scripts plugin runs this script "At Startup of Array" and each 5 minutes.
# Docker sends container traffic through the FORWARD chain. A rule in INPUT or OUTPUT does not stop it.
# So the rules are in the chain DOCKER-USER, which Docker never changes.
#
# Rules for traffic that enters from the bridge of the network mail-out (sv2-mailout):
#   1. Allow the replies of open connections.
#   2. Allow DNS (UDP and TCP 53) to 1.1.1.1 and 1.0.0.1 only.
#   3. Allow TCP 465 to the addresses of smtp.mx.cloudflare.net (Cloudflare Email Sending).
#   4. With --github-window only: allow TCP 443 to the addresses of the GitHub download hosts.
#   5. Reject each other packet. Port 25 and port 80 are included.
# Rules for traffic from the Scout bridges to the host itself (chain INPUT):
#   6. The bridges sv2-mailout, sv2-mailapp, sv2-mailin and sv2-data cannot open a connection to the host.
# IPv6: the Scout networks have no IPv6. The script rejects each IPv6 packet from the mail bridges anyway.
#
# The script builds the new chains first and then swaps them in.
#
# The script fails closed. It installs the reject rules at each run, also when a step before them fails:
#   - If the chain DOCKER-USER does not exist (the script runs before Docker), the script makes the chain.
#     If FORWARD has no jump to DOCKER-USER, the script adds the jump. Docker keeps a chain that exists.
#   - If the relay name does not resolve, the script uses the relay addresses of the old chain.
#     If no old chain exists (after a reboot), the script allows no relay address. Only DNS stays open.
#   - If a GitHub name does not resolve with --github-window, the GitHub window stays closed.
#   In the last two cases the script exits with 1 after it installed the rules. The next run repairs the rules.
set -euo pipefail

PREFIX="${SCOUT_BRIDGE_PREFIX:-sv2}"
OUT_IF="$PREFIX-mailout"
IN_IFS=("$PREFIX-mailout" "$PREFIX-mailapp" "$PREFIX-mailin" "$PREFIX-data")
DNS_SERVERS=(1.1.1.1 1.0.0.1)
RELAY_HOST="smtp.mx.cloudflare.net"
RELAY_PORT=465
GITHUB_HOSTS=(github.com release-assets.githubusercontent.com objects.githubusercontent.com)
FWD_CHAIN="SCOUT-MAIL-OUT"
IN_CHAIN="SCOUT-MAIL-IN"
IPT="${IPTABLES:-iptables}"
IPT6="${IP6TABLES:-ip6tables}"

log() { printf '%s [mail-egress] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >&2; }
die() {
  log "ERROR: $*"
  exit 1
}

resolve4() {
  # Print the IPv4 addresses of host $1, one on each line. A test can set MAIL_EGRESS_RESOLVE_<NAME>.
  local var="MAIL_EGRESS_RESOLVE_${1//[.-]/_}"
  if [[ -n "${!var:-}" ]]; then
    tr ' ' '\n' <<<"${!var}"
    return 0
  fi
  getent ahostsv4 "$1" 2>/dev/null | awk '{print $1}' | sort -u
}

only_ipv4() {
  # Print only the lines of stdin that are an IPv4 address, sorted, each one time.
  grep -E '^([0-9]{1,3}\.){3}[0-9]{1,3}$' | sort -u || true
}

old_relay_ips() {
  # Print the relay addresses of the chain that is in place. Print nothing if the chain does not exist.
  { ipt -S "$FWD_CHAIN" 2>/dev/null || true; } |
    sed -n "s|^-A $FWD_CHAIN -d \\([0-9.]*\\)/32 -p tcp .*--dport $RELAY_PORT -j RETURN\$|\\1|p" | only_ipv4
}

ipt() { "$IPT" -w "$@"; }

remove_chain() {
  # Remove each jump to chain $2 in chain $1 of table filter. Then remove chain $2.
  local parent="$1" chain="$2" tool="${3:-$IPT}" rule
  while read -r rule; do
    [[ -n "$rule" ]] || continue
    # shellcheck disable=SC2086
    "$tool" -w ${rule/-A /-D } 2>/dev/null || true
  done < <("$tool" -w -S "$parent" 2>/dev/null | grep -E -- "-j $chain\$" || true)
  "$tool" -w -F "$chain" 2>/dev/null || true
  "$tool" -w -X "$chain" 2>/dev/null || true
}

show() {
  ipt -S DOCKER-USER 2>/dev/null | grep -E "$FWD_CHAIN" || true
  ipt -S "$FWD_CHAIN" 2>/dev/null || true
  ipt -S INPUT | grep -E "$IN_CHAIN" || true
  ipt -S "$IN_CHAIN" 2>/dev/null || true
  if command -v "$IPT6" >/dev/null 2>&1; then
    "$IPT6" -w -S FORWARD 2>/dev/null | grep -E "$FWD_CHAIN" || true
  fi
}

mode="apply"
case "${1:-}" in
  "") ;;
  --github-window) mode="github" ;;
  --remove) mode="remove" ;;
  --show) mode="show" ;;
  *) die "Unknown option '$1'. Use --github-window, --remove or --show." ;;
esac

[[ "$(id -u)" == "0" ]] || die "Run this script as root."
command -v "$IPT" >/dev/null 2>&1 || die "The program $IPT is missing."

if [[ "$mode" == "show" ]]; then
  show
  exit 0
fi

if [[ "$mode" == "remove" ]]; then
  remove_chain DOCKER-USER "$FWD_CHAIN"
  remove_chain DOCKER-USER "$FWD_CHAIN-NEW"
  remove_chain INPUT "$IN_CHAIN"
  remove_chain INPUT "$IN_CHAIN-NEW"
  if command -v "$IPT6" >/dev/null 2>&1; then
    remove_chain FORWARD "$FWD_CHAIN" "$IPT6"
    remove_chain INPUT "$IN_CHAIN" "$IPT6"
  fi
  log "Removed the mail egress rules."
  exit 0
fi

# The script can run before Docker starts (after a reboot). Then no chain DOCKER-USER exists.
# Make the chain and the jump now, so that the reject rules are in place before the mail container starts.
# Docker keeps a chain DOCKER-USER that exists, and it adds its own jump only when the jump is missing.
if ! ipt -S DOCKER-USER >/dev/null 2>&1; then
  log "The chain DOCKER-USER does not exist. Make it now. Docker keeps it at start."
  ipt -N DOCKER-USER
fi
if ! ipt -C FORWARD -j DOCKER-USER 2>/dev/null; then
  log "FORWARD has no jump to DOCKER-USER. Add the jump as rule 1."
  ipt -I FORWARD 1 -j DOCKER-USER
fi

# Collect each problem. The script installs the rules first and exits with 1 at the end.
problems=()
relay_ips="$(resolve4 "$RELAY_HOST" | only_ipv4)"
if [[ -z "$relay_ips" ]]; then
  relay_ips="$(old_relay_ips)"
  if [[ -n "$relay_ips" ]]; then
    problems+=("The name $RELAY_HOST does not resolve. The rules use the relay addresses of the old chain.")
  else
    problems+=("The name $RELAY_HOST does not resolve and no old chain exists. The rules allow no relay address. Mail cannot go out until the next good run.")
  fi
fi
github_ips=""
if [[ "$mode" == "github" ]]; then
  if [[ ${#problems[@]} -gt 0 ]]; then
    problems+=("The GitHub window stays closed, because the relay name did not resolve.")
  else
    for h in "${GITHUB_HOSTS[@]}"; do
      github_ips+="$(resolve4 "$h")"$'\n'
    done
    github_ips="$(only_ipv4 <<<"$github_ips")"
    [[ -n "$github_ips" ]] || problems+=("The GitHub host names do not resolve. The GitHub window stays closed.")
  fi
fi

# Build the new forward chain.
new="$FWD_CHAIN-NEW"
remove_chain DOCKER-USER "$new"
ipt -N "$new"
ipt -A "$new" -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
for d in "${DNS_SERVERS[@]}"; do
  ipt -A "$new" -p udp -d "$d" --dport 53 -j RETURN
  ipt -A "$new" -p tcp -d "$d" --dport 53 -j RETURN
done
while read -r ip; do
  [[ -z "$ip" ]] || ipt -A "$new" -p tcp -d "$ip" --dport "$RELAY_PORT" -j RETURN
done <<<"$relay_ips"
if [[ -n "$github_ips" ]]; then
  while read -r ip; do
    [[ -z "$ip" ]] || ipt -A "$new" -p tcp -d "$ip" --dport 443 -j RETURN
  done <<<"$github_ips"
fi
ipt -A "$new" -p tcp -j REJECT --reject-with tcp-reset
ipt -A "$new" -j REJECT --reject-with icmp-port-unreachable

# Build the new input chain.
new_in="$IN_CHAIN-NEW"
remove_chain INPUT "$new_in"
ipt -N "$new_in"
ipt -A "$new_in" -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
ipt -A "$new_in" -p tcp -j REJECT --reject-with tcp-reset
ipt -A "$new_in" -j REJECT --reject-with icmp-port-unreachable

# Swap: add the new jumps first, then remove the old chains, then rename the new chains.
ipt -I DOCKER-USER 1 -i "$OUT_IF" -j "$new"
for br in "${IN_IFS[@]}"; do
  ipt -I INPUT 1 -i "$br" -j "$new_in"
done
remove_chain DOCKER-USER "$FWD_CHAIN"
remove_chain INPUT "$IN_CHAIN"
ipt -E "$new" "$FWD_CHAIN"
ipt -E "$new_in" "$IN_CHAIN"

# IPv6: reject all forward and input traffic from the mail bridges.
if command -v "$IPT6" >/dev/null 2>&1 && "$IPT6" -w -S FORWARD >/dev/null 2>&1; then
  remove_chain FORWARD "$FWD_CHAIN" "$IPT6"
  remove_chain INPUT "$IN_CHAIN" "$IPT6"
  "$IPT6" -w -N "$FWD_CHAIN"
  "$IPT6" -w -A "$FWD_CHAIN" -j REJECT
  "$IPT6" -w -N "$IN_CHAIN"
  "$IPT6" -w -A "$IN_CHAIN" -j REJECT
  "$IPT6" -w -I FORWARD 1 -i "$OUT_IF" -j "$FWD_CHAIN"
  for br in "${IN_IFS[@]}"; do
    "$IPT6" -w -I INPUT 1 -i "$br" -j "$IN_CHAIN"
  done
fi

if [[ ${#problems[@]} -gt 0 ]]; then
  for p in "${problems[@]}"; do log "ERROR: $p"; done
  die "The reject rules are in place, but the rules are not complete. Relay addresses: $(paste -sd' ' - <<<"${relay_ips:-none}"). Run this script again."
fi
if [[ "$mode" == "github" ]]; then
  log "Rules applied. The GitHub window is open. Run this script with no option to close it after the first start."
else
  log "Rules applied. Relay addresses: $(paste -sd' ' - <<<"$relay_ips"). The GitHub window is closed."
fi
