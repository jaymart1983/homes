#!/usr/bin/env bash
# Relay test of the mail server (work package M4). scout/ops/ci/mail.sh sources this file.
# Do not run it alone. It uses these helpers of mail.sh: use_project, dc_t, wait_t, folders_of, pass, fail, log.
#
# The test runs a mock of Cloudflare Email Sending (scout/tests/mailrelay/mock_relay.py) on the network
# mail-out. No message leaves the computer. The mock copies the documented rules: implicit TLS on 465,
# user "api_token", token password, suppression check after DATA.
#
# Checks:
#   M4-S4. The netshoot pin of direct-route-test.sh equals the pin in mail.sh.
#   M4-R1. apply-config.sh with a relay token sets the credentials (settings_changed=yes). A second run changes nothing.
#          The token is not in the plan, not in the snapshot and not in the log of apply-config.sh.
#   M4-R2. With the real setting allowInvalidCerts=false, Stalwart refuses the untrusted mock certificate.
#          The mock gets no AUTH and no message.
#   M4-R3. A JMAP send to a remote address reaches the relay over TLS with AUTH user api_token and the token.
#          MAIL FROM is the account address. The Received headers have no public address.
#   M4-R4. A send to a local address goes to the local Inbox. The relay gets nothing for it.
#   M4-R5. A relay rejection after DATA (suppressed recipient) gives a bounce in the Inbox of the sender.
#   M4-R6. apply-config.sh repairs a changed route (test host and allowInvalidCerts) back to the plan.
#   M4-R7. direct-route-test.sh sets direct delivery on purpose, sends, captures port 25 and restores the plan.
#          The recipient domain does not exist (NXDOMAIN under example.com), so no packet goes to the internet and the result is
#          INCONCLUSIVE (exit 2). After the script, the route direct-test is gone and the strategy uses smarthost.
#          The owner runs the same script on the Unraid host with a real address (runbook mail-relay.md).
#   M4-R8. While the captures of direct-route-test.sh run, a netshoot container on mail-out sends TCP SYN packets
#          to port 25 of the mock address. The packets stay on the bridge. The script counts them
#          (port25_bridge above 0, port25_uplink=0) and gives PASS (exit 0). Then the plan is exact again.
#
# Test-only change: for M4-R3 to M4-R5 the test points the route to the mock address and sets
# allowInvalidCerts=true, because the mock has no certificate from a public authority. M4-R6 removes it.

RELAY_MOCK_IP="172.30.240.37"
RELAY_TOKEN_FILE=""

relay_render() {
  # Render the plan with mail.env lines $1 (printf format). Print the plan. Return the exit code of apply-config.sh.
  local d="$WORK/relay-render"
  mkdir -p "$d"
  # shellcheck disable=SC2059 # The format is the argument.
  printf "MAIL_DOMAIN=scoutguide.net\nMAIL_OWNER_NAME=owner\nMAIL_WIFE_NAME=wife\n$1" >"$d/mail.env"
  SCOUT_HOST_ENV="$WORK/none.env" SCOUT_ENV_DIR="$d" bash "$MAILCFG/apply-config.sh" --render 2>/dev/null
}

relay_static_checks() {
  # M4-S1 to M4-S4. They need no Docker.
  local plan token
  token="cfut$(openssl rand -hex 20)"
  plan="$(relay_render "STALWART_RELAY_SECRET=$token\nMAIL_RELAY_USER=\n")" || fail "M4-S1: --render with a relay token failed."
  printf '%s\n' "$plan" >"$WORK/relay-render/plan.ndjson"
  python3 - "$token" "$WORK/relay-render/plan.ndjson" <<'PY' || fail "M4-S1 failed. Read the lines above."
import json, sys
token = sys.argv[1]
text = open(sys.argv[2]).read()
objs = [json.loads(line) for line in text.splitlines() if line.strip()]
errors = []
if token in text:
    errors.append("the token is in the rendered plan.")
route = next(o["value"]["route-relay"] for o in objs if o["object"] == "MtaRoute")
want = {"@type": "Relay", "name": "smarthost", "host": "smtp.mx.cloudflare.net", "port": 465, "implicitTls": True,
        "allowInvalidCerts": False, "protocol": "smtp", "authUsername": "api_token",
        "authSecret": {"@type": "EnvironmentVariable", "variableName": "STALWART_RELAY_SECRET"}}
for k, v in want.items():
    if route.get(k) != v:
        errors.append(f"MtaRoute {k} is {route.get(k)!r}, not {v!r}.")
strategy = next(o["value"]["route"] for o in objs if o["object"] == "MtaOutboundStrategy")
if strategy != {"match": {"0": {"if": "is_local_domain(rcpt_domain)", "then": "'local'"}}, "else": "'smarthost'"}:
    errors.append(f"MtaOutboundStrategy is {strategy!r}. Only local domains may skip the relay.")
for e in errors:
    print("[ci] M4-S1: " + e)
sys.exit(1 if errors else 0)
PY
  pass "M4-S1: the route is smtp.mx.cloudflare.net:465, implicit TLS, certificate checks, user api_token, token from the environment."

  plan="$(relay_render "STALWART_RELAY_SECRET=\nMAIL_RELAY_USER=\n")" || fail "M4-S2: --render with no relay token failed."
  grep -q '"authUsername":null,"authSecret":{"@type":"None"}' <<<"$plan" ||
    fail "M4-S2: the route has credentials with no relay token."
  pass "M4-S2: with no relay token, the route has no credentials."

  relay_render "STALWART_RELAY_SECRET=$token\nMAIL_RELAY_USER=owner@scoutguide.net\n" >/dev/null &&
    fail "M4-S3: apply-config.sh accepts a relay user other than api_token."
  relay_render "STALWART_RELAY_SECRET=short\n" >/dev/null && fail "M4-S3: apply-config.sh accepts a short token."
  relay_render "STALWART_RELAY_SECRET=$token with-space\n" >/dev/null && fail "M4-S3: apply-config.sh accepts a token with a space."
  relay_render "MAIL_RELAY_USER=api_token\n" >/dev/null && fail "M4-S3: apply-config.sh accepts a relay user with no token."
  pass "M4-S3: apply-config.sh refuses a wrong relay user, a bad token and a user with no token."

  local pin
  pin="$(grep -oE 'nicolaka/netshoot:v[0-9.]+@sha256:[0-9a-f]{64}' "$OPS/mail/relay/direct-route-test.sh" | sort -u)"
  [[ -n "$pin" && "$pin" == "$NETSHOOT_IMAGE" ]] ||
    fail "M4-S4: the netshoot pin in direct-route-test.sh ($pin) differs from NETSHOOT_IMAGE in mail.sh."
  grep -qF "\"else\":\"'smarthost'\"" "$MAILCFG/plan.ndjson.tmpl" ||
    fail "M4-S4: plan.ndjson.tmpl has no strategy line that direct-route-test.sh can restore."
  pass "M4-S4: direct-route-test.sh uses the netshoot pin of mail.sh and restores the strategy line of the plan."
}

relay_events() {
  # Print the mock events, one JSON object on each line.
  cat "$WORK/relay/out/events.ndjson" 2>/dev/null || true
}

relay_wait() {
  # Wait up to $2 seconds until the mock event file has a line that contains the text $1.
  local _
  for _ in $(seq 1 "$2"); do
    relay_events | grep -qF -- "$1" && return 0
    sleep 1
  done
  return 1
}

relay_start_mock() {
  mkdir -p "$WORK/relay/out"
  openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 1 -subj "/CN=mock-relay.test" \
    -addext "subjectAltName=DNS:mock-relay.test,IP:$RELAY_MOCK_IP" \
    -keyout "$WORK/relay/relay.key" -out "$WORK/relay/relay.crt" >/dev/null 2>&1 || fail "M4: openssl cannot make the mock certificate."
  chmod 644 "$WORK/relay/relay.key"
  RELAY_TOKEN_FILE="$WORK/relay/token"
  printf 'cfut%s' "$(openssl rand -hex 20)" >"$RELAY_TOKEN_FILE"
  MOCK_RELAY_TOKEN="$(cat "$RELAY_TOKEN_FILE")" docker run -d --name "$SCOUT_COMPOSE_PROJECT-relay-mock" \
    --user "$(id -u):$(id -g)" --network "${SCOUT_COMPOSE_PROJECT}_mail-out" --ip "$RELAY_MOCK_IP" \
    -e MOCK_RELAY_TOKEN -v "$SCOUT_DIR/tests/mailrelay:/mock:ro" -v "$WORK/relay:/relay" \
    "$PYTHON_IMAGE" python -I /mock/mock_relay.py --port 465 --cert /relay/relay.crt --key /relay/relay.key \
    --out /relay/out --domain scoutguide.net >/dev/null || fail "M4: the mock relay did not start."
}

relay_stop_mock() {
  docker rm -f "$SCOUT_COMPOSE_PROJECT-relay-mock" >/dev/null 2>&1 || true
}

relay_admin_start() {
  # Run the mail service as a one-off container in normal mode with a one-time administrator.
  # The test changes the route through this administrator. The container serves mail like the service.
  RELAY_ADMIN_PW="$(openssl rand -hex 16)"
  dc_t stop mail >/dev/null 2>&1
  dc_t run -d --rm --no-deps --name "$SCOUT_COMPOSE_PROJECT-mail-config" \
    -e STALWART_RECOVERY_ADMIN="admin:$RELAY_ADMIN_PW" mail >/dev/null 2>&1 || fail "M4: the admin container did not start."
  local _
  for _ in $(seq 1 60); do
    # In normal mode, the HTTP listeners use only the fixed addresses.
    docker exec "$SCOUT_COMPOSE_PROJECT-mail-config" curl -sf -o /dev/null http://172.30.240.2:8080/healthz/live 2>/dev/null && return 0
    sleep 2
  done
  fail "M4: the admin container is not ready."
}

relay_cli() {
  STALWART_PASSWORD="$RELAY_ADMIN_PW" docker run --rm -i --network "${SCOUT_COMPOSE_PROJECT}_mail-app" \
    -e STALWART_URL=http://172.30.240.2:8080 -e STALWART_USER=admin -e STALWART_PASSWORD \
    "$(grep -oE 'stalwartlabs/cli:[0-9.]+@sha256:[0-9a-f]{64}' "$MAILCFG/apply-config.sh")" --no-color "$@"
}

relay_set_route() {
  # Point the route smarthost to the mock. Argument: allowInvalidCerts (true or false).
  local id
  id="$(relay_cli query MtaRoute --json | grep '"name":"smarthost"' | sed -n 's/.*"id":"\([A-Za-z0-9]*\)".*/\1/p' | head -1)"
  [[ -n "$id" ]] || fail "M4: the route smarthost does not exist."
  relay_cli update MtaRoute "$id" --field "host=$RELAY_MOCK_IP" --field "allowInvalidCerts=$1" >/dev/null ||
    fail "M4: the route change failed."
  relay_cli create Action/ReloadSettings --json '{}' >/dev/null || fail "M4: the settings reload failed."
}

relay_send() {
  # Send one message with send-test.sh. Arguments: recipient, subject, role.
  bash "$OPS/mail/relay/send-test.sh" --to "$1" --subject "$2" --role "${3:-OWNER}" 2>>"$WORK/relay/send.log" ||
    { cat "$WORK/relay/send.log" >&2; fail "M4: send-test.sh failed for $1."; }
}

relay_syn_when_captures_run() {
  # Wait until the two capture containers of direct-route-test.sh run. Then send TCP SYN packets to port 25
  # of the mock address on mail-out. The mock does not listen on port 25. The packets stay on the bridge.
  local _ name ok="no"
  for _ in $(seq 1 180); do
    ok="yes"
    for name in "$SCOUT_COMPOSE_PROJECT-cap25-bridge" "$SCOUT_COMPOSE_PROJECT-cap25-uplink"; do
      [[ "$(docker inspect -f '{{.State.Running}}' "$name" 2>/dev/null || true)" == "true" ]] || ok="no"
    done
    [[ "$ok" == "yes" ]] && break
    sleep 1
  done
  [[ "$ok" == "yes" ]] || return 1
  # tcpdump needs a short time to open the interface.
  sleep 4
  docker run --rm --network "${SCOUT_COMPOSE_PROJECT}_mail-out" "$NETSHOOT_IMAGE" \
    sh -c "for i in 1 2 3; do nc -z -w 2 $RELAY_MOCK_IP 25; sleep 1; done; exit 0" >/dev/null 2>&1
}

relay_test() {
  local out token
  relay_start_mock
  token="$(cat "$RELAY_TOKEN_FILE")"

  # ---- M4-R1
  sed -i.bak -e "s|^STALWART_RELAY_SECRET=.*|STALWART_RELAY_SECRET=$token|" -e 's|^MAIL_RELAY_USER=.*|MAIL_RELAY_USER=|' \
    "$SCOUT_ENV_DIR/mail.env"
  rm -f "$SCOUT_ENV_DIR/mail.env.bak"
  out="$(bash "$MAILCFG/apply-config.sh" 2>"$WORK/relay/apply1.log")" || { cat "$WORK/relay/apply1.log" >&2; fail "M4-R1: apply-config.sh failed."; }
  grep -qx 'settings_changed=yes' <<<"$out" || fail "M4-R1: the relay token did not change the settings."
  out="$(bash "$MAILCFG/apply-config.sh" 2>"$WORK/relay/apply2.log")" || { cat "$WORK/relay/apply2.log" >&2; fail "M4-R1: the second run failed."; }
  grep -qx 'settings_changed=no' <<<"$out" || fail "M4-R1: the second run with the relay token changed a setting."
  SCOUT_ENV_DIR="$SCOUT_ENV_DIR" bash "$MAILCFG/apply-config.sh" --render >"$WORK/relay/plan.ndjson" 2>/dev/null
  grep -q '"authUsername":"api_token","authSecret":{"@type":"EnvironmentVariable","variableName":"STALWART_RELAY_SECRET"}' \
    "$WORK/relay/plan.ndjson" || fail "M4-R1: the plan has no api_token user with the secret from the environment."
  if grep -qF -- "$token" "$WORK/relay/plan.ndjson" "$WORK/relay/apply1.log" "$WORK/relay/apply2.log"; then
    fail "M4-R1: the relay token is in the plan or in the log."
  fi
  # Write the log to a file first. With pipefail, an early stop of grep -q would hide a match.
  dc_t logs mail >"$WORK/relay/mail.log" 2>&1 || true
  if grep -qF -- "$token" "$WORK/relay/mail.log"; then
    fail "M4-R1: the relay token is in the mail log."
  fi
  pass "M4-R1: the relay token sets the credentials. A second run changes nothing. No log has the token."

  # ---- M4-R2
  relay_admin_start
  relay_set_route false
  relay_send tls-check@example.com "relay-tls-check" >/dev/null
  relay_wait '"event": "tls_error"' 60 || fail "M4-R2: Stalwart did not connect to the mock relay: $(relay_events | tail -3)"
  sleep 5
  if relay_events | grep -qE '"event": "(auth_ok|auth_fail|message)"'; then
    fail "M4-R2: Stalwart sent AUTH or a message to a relay with an untrusted certificate."
  fi
  pass "M4-R2: with allowInvalidCerts=false, Stalwart refuses the untrusted relay certificate and sends no credentials."

  # ---- M4-R3
  relay_set_route true
  relay_send friend@example.com "relay-ok" >/dev/null
  relay_wait '"friend@example.com"' 90 || fail "M4-R3: the relay got no message: $(relay_events | tail -5)"
  out="$(relay_events | grep '"friend@example.com"' | grep '"event": "message"' | head -1)"
  [[ -n "$out" ]] || fail "M4-R3: the relay did not accept the message: $(relay_events | tail -3)"
  relay_events | grep -q '"event": "auth_ok".*"user": "api_token"' || fail "M4-R3: no AUTH with the user api_token."
  relay_events | grep -qE '"event": "connect".*"tls": "TLSv1\.[23]"' || fail "M4-R3: the session did not use TLS 1.2 or 1.3."
  grep -q '"sender": "owner@scoutguide.net"' <<<"$out" || fail "M4-R3: MAIL FROM is not owner@scoutguide.net: $out"
  local file
  file="$WORK/relay/out/$(sed -n 's/.*"file": "\([0-9]*\.eml\)".*/\1/p' <<<"$out")"
  grep -q '^Subject: relay-ok' "$file" || fail "M4-R3: the relayed message has the wrong subject."
  python3 - "$file" <<'PY' || fail "M4-R3: a Received header has a public address. Read the lines above."
import email, ipaddress, re, sys
msg = email.message_from_bytes(open(sys.argv[1], "rb").read())
rcvd = msg.get_all("Received", [])
print("[ci] M4-R3: Stalwart wrote %d Received header(s)." % len(rcvd))
bad = []
for value in rcvd:
    flat = " ".join(value.split())
    print("[ci]   Received: " + flat)
    for m in re.finditer(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])", flat):
        try:
            if ipaddress.ip_address(m.group(1)).is_global:
                bad.append(m.group(1))
        except ValueError:
            pass
sys.exit(1 if bad else 0)
PY
  pass "M4-R3: a remote send reaches the relay over TLS with AUTH api_token, MAIL FROM owner@ and no public address."

  # ---- M4-R4
  relay_send wife@scoutguide.net "relay-local" >/dev/null
  sleep 5
  out="$(folders_of WIFE)"
  grep -qx 'relay-local=inbox' <<<"$out" || fail "M4-R4: the local message is not in the Inbox of wife@: $(tr '\n' ' ' <<<"$out")"
  if relay_events | grep -q '"wife@scoutguide.net"'; then
    fail "M4-R4: the relay got the local message."
  fi
  pass "M4-R4: a local send goes to the local Inbox and never to the relay."

  # ---- M4-R5
  relay_send suppressed@example.com "relay-bounce" >/dev/null
  relay_wait '"reason": "suppressed"' 90 || fail "M4-R5: the relay got no message for the suppressed recipient."
  local _ dsn=""
  for _ in $(seq 1 45); do
    dsn="$(folders_of OWNER | grep -vE '^relay-(ok|bounce|tls-check|local)=' || true)"
    [[ -n "$dsn" ]] && break
    sleep 2
  done
  log "M4-R5: owner@ folders: $(folders_of OWNER | tr '\n' ' ')"
  [[ -n "$dsn" ]] || fail "M4-R5: no bounce arrived in the mailbox of owner@ in 90 seconds."
  grep -q '=inbox$' <<<"$dsn" || fail "M4-R5: the bounce is not in the Inbox: $dsn"
  pass "M4-R5: a relay rejection gives a bounce in the Inbox of the sender ($(head -1 <<<"$dsn"))."

  # ---- M4-R6
  docker rm -f "$SCOUT_COMPOSE_PROJECT-mail-config" >/dev/null 2>&1
  out="$(bash "$MAILCFG/apply-config.sh" 2>"$WORK/relay/apply3.log")" || { cat "$WORK/relay/apply3.log" >&2; fail "M4-R6: apply-config.sh failed."; }
  grep -qx 'settings_changed=yes' <<<"$out" || fail "M4-R6: apply-config.sh did not repair the changed route."
  out="$(bash "$MAILCFG/apply-config.sh" 2>"$WORK/relay/apply4.log")" || { cat "$WORK/relay/apply4.log" >&2; fail "M4-R6: apply-config.sh failed."; }
  grep -qx 'settings_changed=no' <<<"$out" || fail "M4-R6: the route is not stable after the repair."
  pass "M4-R6: apply-config.sh sets the route back to smtp.mx.cloudflare.net with certificate checks."

  # ---- M4-R7
  local rc=0
  out="$(bash "$OPS/mail/relay/direct-route-test.sh" --to nobody@m4-direct-test.example.com --seconds 15 2>"$WORK/relay/direct.log")" || rc=$?
  log "M4-R7: $out"
  [[ "$rc" -eq 2 && "$out" == *"port25_uplink=0 result=INCONCLUSIVE"* ]] ||
    { cat "$WORK/relay/direct.log" >&2; fail "M4-R7: direct-route-test.sh gave exit code $rc and '$out', not INCONCLUSIVE."; }
  if relay_events | grep -q '"nobody@m4-direct-test.example.com"'; then
    fail "M4-R7: the relay got the message of the direct-route test."
  fi
  relay_admin_start
  # Read each answer first. grep -q stops early, and with pipefail the CLI then fails with "broken pipe".
  local routes strategy
  routes="$(relay_cli query MtaRoute --json)"
  strategy="$(relay_cli snapshot --quiet MtaOutboundStrategy)"
  grep -qF '"name":"direct-test"' <<<"$routes" && fail "M4-R7: the route direct-test still exists."
  grep -qF '"name":"smarthost"' <<<"$routes" || fail "M4-R7: the route smarthost is missing after the test."
  grep -qF "'smarthost'" <<<"$strategy" || fail "M4-R7: the strategy does not use smarthost after the test: $strategy"
  docker rm -f "$SCOUT_COMPOSE_PROJECT-mail-config" >/dev/null 2>&1
  out="$(bash "$MAILCFG/apply-config.sh" 2>"$WORK/relay/apply5.log")" || { cat "$WORK/relay/apply5.log" >&2; fail "M4-R7: apply-config.sh failed."; }
  grep -qx 'settings_changed=no' <<<"$out" || fail "M4-R7: the settings after the direct-route test differ from the plan."
  pass "M4-R7: direct-route-test.sh sets direct delivery, captures port 25 and restores the plan exactly."

  # ---- M4-R8
  local syn_pid bridge_n
  relay_syn_when_captures_run &
  syn_pid=$!
  rc=0
  out="$(bash "$OPS/mail/relay/direct-route-test.sh" --to nobody@m4-direct-test.example.com --seconds 20 2>"$WORK/relay/direct2.log")" || rc=$?
  wait "$syn_pid" || { cat "$WORK/relay/direct2.log" >&2; fail "M4-R8: the test did not send a packet to port 25 on the bridge."; }
  log "M4-R8: $out"
  bridge_n="$(sed -n 's/^port25_bridge=\([0-9]*\) .*/\1/p' <<<"$out")"
  [[ "$rc" -eq 0 && "$out" == *"port25_uplink=0 result=PASS" && "${bridge_n:-0}" -gt 0 ]] ||
    { cat "$WORK/relay/direct2.log" >&2; fail "M4-R8: direct-route-test.sh gave exit code $rc and '$out', not PASS with port25_bridge above 0."; }
  out="$(bash "$MAILCFG/apply-config.sh" 2>"$WORK/relay/apply6.log")" || { cat "$WORK/relay/apply6.log" >&2; fail "M4-R8: apply-config.sh failed."; }
  grep -qx 'settings_changed=no' <<<"$out" || fail "M4-R8: the settings after the second direct-route test differ from the plan."
  pass "M4-R8: direct-route-test.sh counts port 25 packets on the bridge ($bridge_n) and gives PASS with none on the uplink."
  relay_stop_mock
}

relay_only() {
  # mail.sh --relay: one project with db and mail, then the relay test.
  local A="$WORK/r" out
  # shellcheck disable=SC2034 # write_envs in mail.sh reads it.
  MAIL_DB_PASSWORD="$(openssl rand -hex 24)"
  docker pull -q "$STALWART_IMAGE" >/dev/null
  trap 'cleanup_project "${PROJECT}r"; rm -rf "$WORK"' EXIT
  use_project "${PROJECT}r" "$A"
  write_envs "$A"
  start_db
  out="$(bash "$MAILCFG/apply-config.sh" 2>"$WORK/apply-r.log")" || { cat "$WORK/apply-r.log" >&2; fail "M4: apply-config.sh failed."; }
  grep -qx 'settings_changed=yes' <<<"$out" || fail "M4: the first run of apply-config.sh reported no change."
  relay_test
}
