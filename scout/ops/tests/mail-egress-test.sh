#!/usr/bin/env bash
# Test of scout/ops/host/mail-egress.sh (work package M1). scout/ops/ci/mail.sh runs this file in a
# privileged netshoot container. The container has its own network namespace, so the test changes no
# firewall rule of the Docker host.
#
# Model of the Unraid host inside the container:
#   - namespace "ctr": the mail container, 172.30.240.34 on the bridge m1x-mailout (172.30.240.33).
#   - namespace "net": the internet. It holds 1.1.1.1, 1.0.0.1, a relay address, a GitHub address and
#     two other hosts. Each host listens on TCP 25, 53, 80, 443 and 465, and on UDP 53.
#   - the root namespace: the Docker host. FORWARD jumps to DOCKER-USER first, as Docker does.
#
# Usage: mail-egress-test.sh /path/to/mail-egress.sh
set -euo pipefail
SCRIPT="$1"
export SCOUT_BRIDGE_PREFIX="m1x"
export MAIL_EGRESS_RESOLVE_smtp_mx_cloudflare_net="162.159.205.26 162.159.205.27"
export MAIL_EGRESS_RESOLVE_github_com="140.82.112.3"
export MAIL_EGRESS_RESOLVE_release_assets_githubusercontent_com="185.199.108.133"
export MAIL_EGRESS_RESOLVE_objects_githubusercontent_com="185.199.108.133"
RELAY=162.159.205.26
GITHUB=140.82.112.3
OTHER=203.0.113.80
HOST_IP=172.30.240.33

fails=0
pass() { printf '[egress-test] PASS: %s\n' "$*"; }
bad() {
  printf '[egress-test] FAIL: %s\n' "$*"
  fails=$((fails + 1))
}

# ---------------------------------------------------------------- topology
ip netns add ctr
ip netns add net
ip link add m1x-mailout type bridge
ip addr add "$HOST_IP/28" dev m1x-mailout
ip link set m1x-mailout up
ip link add veth-ctr type veth peer name veth-ctr-br
ip link set veth-ctr netns ctr
ip link set veth-ctr-br master m1x-mailout up
ip -n ctr addr add 172.30.240.34/28 dev veth-ctr
ip -n ctr link set veth-ctr up
ip -n ctr link set lo up
ip -n ctr route add default via "$HOST_IP"
# A second bridge for the INPUT rule: m1x-data with the host at 172.30.241.1.
ip link add m1x-data type bridge
ip addr add 172.30.241.1/28 dev m1x-data
ip link set m1x-data up
ip link add veth-d type veth peer name veth-d-br
ip link set veth-d netns ctr
ip link set veth-d-br master m1x-data up
ip -n ctr addr add 172.30.241.2/28 dev veth-d
ip -n ctr link set veth-d up

ip link add veth-up type veth peer name veth-net
ip link set veth-net netns net
ip addr add 198.18.0.1/24 dev veth-up
ip link set veth-up up
ip -n net addr add 198.18.0.2/24 dev veth-net
ip -n net link set veth-net up
ip -n net link set lo up
for a in 1.1.1.1 1.0.0.1 "$RELAY" 162.159.205.27 "$GITHUB" "$OTHER" 185.199.108.133; do
  ip -n net addr add "$a/32" dev lo
  ip route add "$a/32" via 198.18.0.2
done
ip -n net route add default via 198.18.0.1
sysctl -q -w net.ipv4.ip_forward=1

# Docker model: FORWARD jumps to DOCKER-USER first. Docker accepts the rest.
iptables -w -N DOCKER-USER
iptables -w -A DOCKER-USER -j RETURN
iptables -w -A FORWARD -j DOCKER-USER
iptables -w -P FORWARD ACCEPT

# Listeners in the internet namespace and on the host.
for p in 25 53 80 443 465; do
  ip netns exec net socat -T2 "TCP-LISTEN:$p,fork,reuseaddr" SYSTEM:'echo ok' >/dev/null 2>&1 &
done
# A UDP reply must come from the address that the client asked. So bind one UDP listener to each address.
for a in 1.1.1.1 "$OTHER"; do
  ip netns exec net socat -T2 "UDP4-RECVFROM:53,bind=$a,fork" SYSTEM:'echo ok' >/dev/null 2>&1 &
done
socat -T2 TCP-LISTEN:80,fork,reuseaddr SYSTEM:'echo ok' >/dev/null 2>&1 &
sleep 1

# Read the reply first. socat can end with an error after the reply (ICMP), and pipefail would hide the reply.
tcp_ok() {
  local out
  out="$(ip netns exec ctr timeout 4 socat -T2 - "TCP:$1:$2,connect-timeout=2" </dev/null 2>/dev/null || true)"
  grep -q ok <<<"$out"
}
udp_ok() {
  local out
  out="$(printf 'q\n' | ip netns exec ctr timeout 4 socat -T2 - "UDP4:$1:$2" 2>/dev/null || true)"
  grep -q ok <<<"$out"
}
expect_tcp() {
  # Arguments: open|closed, address, port, text.
  if tcp_ok "$2" "$3"; then
    [[ "$1" == "open" ]] && pass "$4" || bad "$4 (the connection opened)"
  else
    [[ "$1" == "closed" ]] && pass "$4" || bad "$4 (the connection failed)"
  fi
}

# ---------------------------------------------------------------- before the rules
expect_tcp open "$OTHER" 25 "Before the rules, the model lets port 25 through (the test topology works)."
if udp_ok "$OTHER" 53; then pass "Before the rules, the model lets UDP 53 through."; else bad "The test model does not pass UDP 53."; fi

# ---------------------------------------------------------------- default rules
bash "$SCRIPT"
expect_tcp closed "$OTHER" 25 "TCP 25 to any host fails."
expect_tcp closed "$RELAY" 25 "TCP 25 to the relay address fails."
expect_tcp closed "$OTHER" 80 "TCP 80 to any host fails."
expect_tcp closed 1.1.1.1 80 "TCP 80 to 1.1.1.1 fails."
expect_tcp closed "$OTHER" 465 "TCP 465 to a host that is not the relay fails."
expect_tcp closed "$OTHER" 53 "TCP 53 to a DNS server that is not 1.1.1.1 or 1.0.0.1 fails."
expect_tcp closed "$GITHUB" 443 "TCP 443 to GitHub fails while the GitHub window is closed."
expect_tcp closed "$OTHER" 443 "TCP 443 to any host fails."
expect_tcp open "$RELAY" 465 "TCP 465 to the relay address works."
expect_tcp open 162.159.205.27 465 "TCP 465 to the second relay address works."
expect_tcp open 1.1.1.1 53 "TCP 53 to 1.1.1.1 works."
expect_tcp open 1.0.0.1 53 "TCP 53 to 1.0.0.1 works."
if udp_ok 1.1.1.1 53; then pass "UDP 53 to 1.1.1.1 works."; else bad "UDP 53 to 1.1.1.1 fails."; fi
if udp_ok "$OTHER" 53; then bad "UDP 53 to another DNS server works."; else pass "UDP 53 to another DNS server fails."; fi
expect_tcp closed "$HOST_IP" 80 "TCP 80 to the host on the mail-out bridge fails (INPUT)."
expect_tcp closed 172.30.241.1 80 "TCP 80 to the host on the data bridge fails (INPUT)."

# ---------------------------------------------------------------- idempotent
before="$(iptables -w -S)"
bash "$SCRIPT"
after="$(iptables -w -S)"
if [[ "$before" == "$after" ]]; then pass "A second run gives the same rules."; else bad "A second run changed the rules."; fi
[[ "$(iptables -w -S DOCKER-USER | grep -c SCOUT-MAIL-OUT)" == "1" ]] && pass "DOCKER-USER has exactly one jump." || bad "DOCKER-USER does not have exactly one jump."

# ---------------------------------------------------------------- GitHub window
bash "$SCRIPT" --github-window
expect_tcp open "$GITHUB" 443 "TCP 443 to GitHub works while the window is open."
expect_tcp open 185.199.108.133 443 "TCP 443 to the GitHub download host works while the window is open."
expect_tcp closed "$OTHER" 443 "TCP 443 to another host fails while the window is open."
expect_tcp closed "$OTHER" 25 "TCP 25 fails while the window is open."
bash "$SCRIPT"
expect_tcp closed "$GITHUB" 443 "TCP 443 to GitHub fails after the window is closed."

# ---------------------------------------------------------------- name failure keeps the old rules
rules_before="$(iptables -w -S)"
# A value of one space makes the test resolver return no address.
if MAIL_EGRESS_RESOLVE_smtp_mx_cloudflare_net=" " bash "$SCRIPT" >/dev/null 2>&1; then
  bad "The script did not fail when the relay name did not resolve."
else
  pass "The script fails when the relay name does not resolve."
fi
[[ "$(iptables -w -S)" == "$rules_before" ]] && pass "The old rules stay when the relay name does not resolve." || bad "The rules changed after a name failure."
expect_tcp closed "$OTHER" 25 "TCP 25 still fails after a name failure."
expect_tcp open "$RELAY" 465 "TCP 465 to the old relay address still works after a name failure."
# A name failure closes an open GitHub window. The old relay addresses stay.
bash "$SCRIPT" --github-window
MAIL_EGRESS_RESOLVE_smtp_mx_cloudflare_net=" " bash "$SCRIPT" >/dev/null 2>&1 || true
expect_tcp closed "$GITHUB" 443 "A name failure closes an open GitHub window."
expect_tcp open "$RELAY" 465 "TCP 465 to the old relay address works after a name failure with an open window."

# ---------------------------------------------------------------- remove
bash "$SCRIPT" --remove
if iptables -w -S | grep -q SCOUT-MAIL; then bad "--remove left a rule."; else pass "--remove removes each rule."; fi
expect_tcp open "$OTHER" 25 "After --remove, the model lets port 25 through again."

# ---------------------------------------------------------------- name failure with no old rules (after a reboot)
# After a reboot no old rule exists. The script must install the closed rules and exit with 1.
closed_checks() {
  # Argument: the text of the case. Each port that is not DNS must be closed.
  expect_tcp closed "$OTHER" 25 "TCP 25 fails ($1)."
  expect_tcp closed "$RELAY" 25 "TCP 25 to the relay address fails ($1)."
  expect_tcp closed "$OTHER" 80 "TCP 80 fails ($1)."
  expect_tcp closed "$OTHER" 465 "TCP 465 to another host fails ($1)."
  expect_tcp closed "$RELAY" 465 "TCP 465 to the old relay address fails ($1)."
  expect_tcp closed "$GITHUB" 443 "TCP 443 to GitHub fails ($1)."
  expect_tcp open 1.1.1.1 53 "TCP 53 to 1.1.1.1 works ($1)."
  expect_tcp closed "$HOST_IP" 80 "TCP 80 to the host fails ($1)."
}
if MAIL_EGRESS_RESOLVE_smtp_mx_cloudflare_net=" " bash "$SCRIPT" >/dev/null 2>&1; then
  bad "The script did not fail when the relay name did not resolve and no old rule existed."
else
  pass "The script fails when the relay name does not resolve and no old rule exists."
fi
closed_checks "name failure, no old rules"
# The GitHub window must not open when the relay name does not resolve.
bash "$SCRIPT" --remove
if MAIL_EGRESS_RESOLVE_smtp_mx_cloudflare_net=" " bash "$SCRIPT" --github-window >/dev/null 2>&1; then
  bad "The script with --github-window did not fail when the relay name did not resolve."
else
  pass "The script with --github-window fails when the relay name does not resolve."
fi
closed_checks "name failure with --github-window, no old rules"
# The GitHub names fail, the relay name resolves, no old rule exists: relay open, GitHub closed, exit 1.
bash "$SCRIPT" --remove
if MAIL_EGRESS_RESOLVE_github_com=" " MAIL_EGRESS_RESOLVE_release_assets_githubusercontent_com=" " \
  MAIL_EGRESS_RESOLVE_objects_githubusercontent_com=" " bash "$SCRIPT" --github-window >/dev/null 2>&1; then
  bad "The script did not fail when the GitHub names did not resolve."
else
  pass "The script fails when the GitHub names do not resolve."
fi
expect_tcp closed "$OTHER" 25 "TCP 25 fails (GitHub name failure, no old rules)."
expect_tcp closed "$GITHUB" 443 "TCP 443 to GitHub fails (GitHub name failure, no old rules)."
expect_tcp open "$RELAY" 465 "TCP 465 to the relay works (GitHub name failure, no old rules)."
# The next good run opens the relay port again.
MAIL_EGRESS_RESOLVE_smtp_mx_cloudflare_net=" " bash "$SCRIPT" >/dev/null 2>&1 || true
bash "$SCRIPT"
expect_tcp open "$RELAY" 465 "TCP 465 to the relay works after the next good run."
expect_tcp closed "$OTHER" 25 "TCP 25 fails after the next good run."

# ---------------------------------------------------------------- an old chain with no jump is not an old rule
bash "$SCRIPT"
iptables -w -D DOCKER-USER -i m1x-mailout -j SCOUT-MAIL-OUT
expect_tcp open "$OTHER" 25 "With no jump, the model lets port 25 through (the test of the next check works)."
MAIL_EGRESS_RESOLVE_smtp_mx_cloudflare_net=" " bash "$SCRIPT" >/dev/null 2>&1 || true
# The script reads the relay addresses from the old chain and adds the jump again.
expect_tcp closed "$OTHER" 25 "TCP 25 fails (name failure, old chain with no jump)."
expect_tcp closed "$OTHER" 80 "TCP 80 fails (name failure, old chain with no jump)."
expect_tcp closed "$OTHER" 465 "TCP 465 to another host fails (name failure, old chain with no jump)."
expect_tcp open "$RELAY" 465 "TCP 465 to the old relay address works (name failure, old chain with no jump)."

# ---------------------------------------------------------------- no DOCKER-USER chain (the script runs before Docker)
bash "$SCRIPT" --remove
iptables -w -D FORWARD -j DOCKER-USER
iptables -w -F DOCKER-USER
iptables -w -X DOCKER-USER
expect_tcp open "$OTHER" 25 "With no DOCKER-USER chain, the model lets port 25 through."
if bash "$SCRIPT"; then pass "The script succeeds when the chain DOCKER-USER does not exist."; else bad "The script failed when the chain DOCKER-USER did not exist."; fi
iptables -w -S DOCKER-USER 2>/dev/null | grep -q -- "-i m1x-mailout -j SCOUT-MAIL-OUT" &&
  pass "The script made the chain DOCKER-USER with the jump." || bad "DOCKER-USER has no jump after a run with no chain."
expect_tcp closed "$OTHER" 25 "TCP 25 fails after a run with no DOCKER-USER chain."
expect_tcp closed "$OTHER" 80 "TCP 80 fails after a run with no DOCKER-USER chain."
expect_tcp open "$RELAY" 465 "TCP 465 to the relay works after a run with no DOCKER-USER chain."
# Docker model at start: Docker adds the jump from FORWARD only when it is missing. It keeps the rules of the chain.
iptables -w -C FORWARD -j DOCKER-USER 2>/dev/null || iptables -w -I FORWARD 1 -j DOCKER-USER
[[ "$(iptables -w -S FORWARD | grep -c -- '-j DOCKER-USER')" == "1" ]] && pass "FORWARD has exactly one jump to DOCKER-USER." || bad "FORWARD does not have exactly one jump to DOCKER-USER."
before="$(iptables -w -S)"
bash "$SCRIPT"
[[ "$(iptables -w -S)" == "$before" ]] && pass "A second run after the chain was made gives the same rules." || bad "A second run after the chain was made changed the rules."

# No DOCKER-USER chain and no relay address at the same time.
bash "$SCRIPT" --remove
iptables -w -D FORWARD -j DOCKER-USER
iptables -w -F DOCKER-USER
iptables -w -X DOCKER-USER
MAIL_EGRESS_RESOLVE_smtp_mx_cloudflare_net=" " bash "$SCRIPT" >/dev/null 2>&1 || true
closed_checks "no DOCKER-USER chain and name failure"

if [[ $fails -gt 0 ]]; then
  printf '[egress-test] %s check(s) failed.\n' "$fails"
  exit 1
fi
printf '[egress-test] All checks passed.\n'
