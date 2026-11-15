#!/usr/bin/env bash
# Direct-delivery check of the outbound mail path (work package M4).
# Design check: "With a wrong route set to direct delivery on purpose, the send fails and no packet
# leaves on port 25 (host capture)."
#
# The script does these steps:
#   1. Stop the mail service. Start the same service as a one-off container with a one-time administrator.
#   2. Add the route "direct-test" (direct MX delivery). Point the remote route of the strategy to it.
#   3. Start two packet captures for TCP destination port 25:
#      - on the bridge of the network mail-out. It shows that Stalwart tried port 25.
#      - on the uplink interface of the host (the interface of the default route). It must stay empty.
#   4. Send one message to --to with send-test.sh. Wait --seconds seconds.
#   5. Set the strategy back to the relay, remove the route "direct-test" and run apply-config.sh.
#
# Usage (as root on the Unraid host):
#   direct-route-test.sh --to ADDRESS [--seconds 90]
#
# Use your own Gmail address for --to. The message stays in the Stalwart queue. After step 5, Stalwart
# can send it again through the relay. So the message can arrive later. This is correct.
#
# Output: one line "port25_bridge=<n> port25_uplink=<n> result=<PASS|FAIL|INCONCLUSIVE|RESTORE-FAILED>".
# Exit code:
#   0  PASS. Stalwart tried port 25 and no packet left the host.
#   1  FAIL. A packet left the host on port 25. The script also uses 1 when it stops with an ERROR line
#      and no result line (for example, a capture did not run). Then the test gives no proof.
#   2  INCONCLUSIVE. Stalwart did not try port 25.
#   3  RESTORE-FAILED. apply-config.sh failed at the end. The mail service can be stopped, or the remote
#      route can still be direct-test. Run apply-config.sh again now. The packet numbers are still valid.
# If the app container runs, the script stops it for the test and starts it again at the end.
set -euo pipefail
SCRIPT_NAME="mail-direct-route-test"
# shellcheck source=../../lib/common.sh
source "$(dirname "$0")/../../lib/common.sh"

HERE="$(cd "$(dirname "$0")" && pwd)"
MAIL_APP_IP="172.30.240.2"
# Keep this pin equal to NETSHOOT_IMAGE in scout/ops/ci/mail.sh.
NETSHOOT_IMAGE="nicolaka/netshoot:v0.16@sha256:b09d9b21381f47a79b3cbcb30da25266dc17186ea00ae65e99fdc51396f48e70"

to=""
seconds=90
while [[ $# -gt 0 ]]; do
  case "$1" in
    --to) to="${2:-}"; shift 2 ;;
    --seconds) seconds="${2:-}"; shift 2 ;;
    *) die "Unknown option '$1'. Use --to and --seconds." ;;
  esac
done
[[ "$to" =~ ^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$ ]] || die "Give one recipient address with --to."
[[ "$seconds" =~ ^[0-9]+$ && "$seconds" -ge 10 && "$seconds" -le 900 ]] || die "--seconds must be a number from 10 to 900."

load_host_env
NET_APP="${SCOUT_COMPOSE_PROJECT}_mail-app"
CTR="${SCOUT_COMPOSE_PROJECT}-mail-config"
CAP_BRIDGE="${SCOUT_COMPOSE_PROJECT}-cap25-bridge"
CAP_UPLINK="${SCOUT_COMPOSE_PROJECT}-cap25-uplink"
BRIDGE_IF="${SCOUT_BRIDGE_PREFIX:-sv2}-mailout"
STALWART_CLI_IMAGE="$(grep -oE 'stalwartlabs/cli:[0-9.]+@sha256:[0-9a-f]{64}' "$HERE/../stalwart/apply-config.sh" | head -1)"
[[ -n "$STALWART_CLI_IMAGE" ]] || die "No Stalwart CLI image pin was found in apply-config.sh."
STRATEGY_LINE="$(grep '"object":"MtaOutboundStrategy"' "$HERE/../stalwart/plan.ndjson.tmpl")"
[[ "$STRATEGY_LINE" == *"'smarthost'"* ]] || die "plan.ndjson.tmpl has no MtaOutboundStrategy line with the route smarthost."

hostnet() {
  # Run a command of the netshoot image in the network namespace of the host.
  docker run --rm --network host "$NETSHOOT_IMAGE" "$@"
}

uplink_if="$(hostnet ip -4 route show default | awk '{for (i = 1; i < NF; i++) if ($i == "dev") {print $(i + 1); exit}}')"
[[ -n "$uplink_if" ]] || die "The host has no default route. The uplink interface is not known."
hostnet ip link show "$BRIDGE_IF" >/dev/null 2>&1 || die "The bridge $BRIDGE_IF does not exist. Start the mail service first."

work="$(mktemp -d "${TMPDIR:-/tmp}/scout-direct-route.XXXXXX")"
chmod 755 "$work"
on_exit "rm -rf '$work'"
STALWART_PASSWORD="$(openssl rand -hex 24)"
export STALWART_PASSWORD

cli() {
  # Run stalwart-cli against the one-time administrator. The password comes from the environment only.
  docker run --rm -i --network "$NET_APP" -v "$work:/work:ro" -w /work \
    -e STALWART_URL="http://$MAIL_APP_IP:8080" -e STALWART_USER=admin -e STALWART_PASSWORD \
    "$STALWART_CLI_IMAGE" --no-color "$@"
}

stop_captures() {
  docker stop -t 5 "$CAP_BRIDGE" "$CAP_UPLINK" >/dev/null 2>&1 || true
  docker rm -f "$CAP_BRIDGE" "$CAP_UPLINK" >/dev/null 2>&1 || true
}

captures_running() {
  # Stop the script if a capture container does not run. $1 says when. A capture that does not run gives
  # 0 packets, and 0 packets on the uplink would be a false proof.
  local name state
  for name in "$CAP_BRIDGE" "$CAP_UPLINK"; do
    state="$(docker inspect -f '{{.State.Running}}' "$name" 2>/dev/null || true)"
    if [[ "$state" != "true" ]]; then
      docker logs --tail 5 "$name" >&2 2>&1 || true
      die "The capture container $name does not run $1. The test gives no proof. Read the lines above."
    fi
  done
}

restore_done="no"
restore_ok="yes"
restore() {
  # Set the strategy back to the relay. Remove the test route. Then apply the full plan again.
  [[ "$restore_done" == "yes" ]] && return 0
  restore_done="yes"
  if docker inspect "$CTR" >/dev/null 2>&1; then
    printf '%s\n' "$STRATEGY_LINE" >"$work/restore.ndjson"
    chmod 644 "$work/restore.ndjson"
    cli apply --file /work/restore.ndjson --quiet >&2 || log "WARNING: the strategy reset failed. apply-config.sh sets it next."
    local id routes
    routes="$(cli query MtaRoute --json || true)"
    for id in $(grep -F '"name":"direct-test"' <<<"$routes" | sed -n 's/.*"id":"\([A-Za-z0-9]*\)".*/\1/p'); do
      cli delete MtaRoute --ids "$id" >/dev/null || log "WARNING: the route direct-test was not removed."
    done
    docker rm -f "$CTR" >/dev/null 2>&1 || true
  fi
  log "Run apply-config.sh. It sets each mail setting back to the plan and starts the mail service."
  if ! bash "$HERE/../stalwart/apply-config.sh" | tail -1 >&2; then
    restore_ok="no"
    log "ERROR: apply-config.sh failed. Run it again now. Until then, the mail service can be stopped or remote mail can use the direct route."
  fi
}

app_was_running="no"
if [[ -n "$(dc ps -q app 2>/dev/null | head -1)" ]]; then
  app_was_running="yes"
fi
on_exit '[[ "$app_was_running" == "yes" ]] && dc up -d --no-deps app >/dev/null 2>&1'
on_exit restore
on_exit stop_captures

# ---------------------------------------------------------------- 1. admin container
if [[ "$app_was_running" == "yes" ]]; then
  log "Stop the app container. send-test.sh needs the app address."
  dc stop app >/dev/null
fi
log "Stop the mail service. Start it as a one-off container with a one-time administrator."
dc rm -s -f mail >/dev/null 2>&1 || true
docker rm -f "$CTR" >/dev/null 2>&1 || true
dc run -d --rm --no-deps --name "$CTR" -e STALWART_RECOVERY_ADMIN="admin:$STALWART_PASSWORD" mail >/dev/null
ready="no"
for _ in $(seq 1 60); do
  if docker exec "$CTR" curl -sf -o /dev/null "http://$MAIL_APP_IP:8080/healthz/live" 2>/dev/null; then
    ready="yes"
    break
  fi
  sleep 2
done
[[ "$ready" == "yes" ]] || die "The one-off mail container did not start in 120 seconds."

# ---------------------------------------------------------------- 2. wrong route on purpose
log "Set the remote route to direct MX delivery (route direct-test)."
cat >"$work/direct.ndjson" <<'EOF'
{"@type":"upsert","object":"MtaRoute","matchOn":["name"],"value":{"route-direct":{"@type":"Mx","name":"direct-test","description":"M4 direct-delivery test. direct-route-test.sh removes it."}}}
{"@type":"update","object":"MtaOutboundStrategy","value":{"route":{"match":{"0":{"if":"is_local_domain(rcpt_domain)","then":"'local'"}},"else":"'direct-test'"}}}
EOF
chmod 644 "$work/direct.ndjson"
cli apply --file /work/direct.ndjson --quiet >&2
cli create Action/ReloadSettings --json '{}' >/dev/null
# Read the full list first. grep -q stops early, and the CLI then fails with "broken pipe".
routes="$(cli query MtaRoute --json)"
grep -qF '"name":"direct-test"' <<<"$routes" || die "The route direct-test does not exist after the change."

# ---------------------------------------------------------------- 3. captures
log "Start the captures on $BRIDGE_IF and on $uplink_if."
for pair in "$CAP_BRIDGE:$BRIDGE_IF" "$CAP_UPLINK:$uplink_if"; do
  docker run -d --name "${pair%%:*}" --network host --cap-add NET_ADMIN --cap-add NET_RAW -v "$work:/cap" \
    "$NETSHOOT_IMAGE" tcpdump -U -n -i "${pair#*:}" -w "/cap/${pair%%:*}.pcap" 'tcp dst port 25' >/dev/null
done
sleep 3
captures_running "3 seconds after its start"

# ---------------------------------------------------------------- 4. send and wait
bash "$HERE/send-test.sh" --to "$to" --subject "Scout M4 direct-route test $(date -u +%Y-%m-%dT%H:%M:%SZ)" >&2
log "Wait $seconds seconds. Stalwart tries direct delivery in this time."
sleep "$seconds"
captures_running "at the end of the wait time"
stop_captures

count() {
  # Print the number of packets in the capture file $1.
  # A capture that ran always writes the file, also with 0 packets. A missing or empty file is an error.
  [[ -s "$work/$1.pcap" ]] || die "The capture file $1.pcap is missing or empty. The test gives no proof."
  docker run --rm --network none -v "$work:/cap:ro" "$NETSHOOT_IMAGE" tcpdump -n -r "/cap/$1.pcap" 2>/dev/null | wc -l | tr -d ' '
}
bridge_n="$(count "$CAP_BRIDGE")"
uplink_n="$(count "$CAP_UPLINK")"
[[ "$bridge_n" =~ ^[0-9]+$ && "$uplink_n" =~ ^[0-9]+$ ]] || die "A packet count is not a number. The test gives no proof."

# ---------------------------------------------------------------- 5. restore
restore

if [[ "$uplink_n" -gt 0 ]]; then
  result="FAIL"
  code=1
elif [[ "$bridge_n" -eq 0 ]]; then
  result="INCONCLUSIVE"
  code=2
else
  result="PASS"
  code=0
fi
if [[ "$restore_ok" != "yes" ]]; then
  log "ERROR: the capture result was $result. The restore failed, so the result is RESTORE-FAILED."
  result="RESTORE-FAILED"
  code=3
fi
printf 'port25_bridge=%s port25_uplink=%s result=%s\n' "$bridge_n" "$uplink_n" "$result"
exit "$code"
