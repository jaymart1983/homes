#!/usr/bin/env bash
# M5a live check: the mail API code against a real Stalwart server (work package M5a).
#
# The script uses its own internal Docker network, so it does not collide with the fixed subnets of
# scout/ops/ci/mail.sh. It does these steps:
#   1. Start PostgreSQL (alias db) and Stalwart (the pinned image of apply-config.sh) on an internal network.
#   2. Apply the Domain and Account part of plan.ndjson.tmpl with the pinned stalwart-cli.
#   3. Make one JMAP API key for each account. Each key works only from the runner address.
#      The key file has the form of apply-config.sh (MAIL_JMAP_KEY_<SLOT>, MAIL_JMAP_ACCOUNT_<SLOT>).
#   4. Run scout/tests/mail/live_check.py in the app image at the runner address.
#   5. Work package M7a: start the mock relay of scout/tests/mailrelay/mock_relay.py on the same network
#      and run scout/tests/mail/live_send_check.py. The route smarthost of the test plan points to the mock.
#      The mock has no certificate from a public authority, so the test route sets allowInvalidCerts=true.
#      The real plan keeps allowInvalidCerts=false (scout/ops/ci/mail.sh, checks M4-S1 and M4-R2).
# The network is internal. No container of this script can reach the internet.
#
# Environment:
#   CI_TAG            Unique suffix for names. Default: m5a-live-<process id>.
#   MAIL_API_IMAGE    App image with the code under test. Default: scout-app:m5a.
#                     Build it first: docker build --target app -t scout-app:m5a scout
#   MAIL_API_SUBNET   Subnet prefix of the test network (a /24 is used). Default: 10.231.73.
#   MAIL_TEST_WORK_BASE  Work folder base. Default: $HOME/.cache/scout-mail-tests (Colima shares $HOME only).
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

CI_TAG="$(tr 'A-Z_' 'a-z-' <<<"${CI_TAG:-m5a-live-$$}")"
APP_IMAGE="${MAIL_API_IMAGE:-scout-app:m5a}"
PREFIX="${MAIL_API_SUBNET:-10.231.73}"
MAILCFG="$SCOUT_DIR/ops/mail/stalwart"
STALWART_IMAGE="$(grep -oE 'stalwartlabs/stalwart:v[0-9.]+@sha256:[0-9a-f]{64}' "$MAILCFG/apply-config.sh" | head -1)"
CLI_IMAGE="$(grep -oE 'stalwartlabs/cli:[0-9.]+@sha256:[0-9a-f]{64}' "$MAILCFG/apply-config.sh" | head -1)"
NET="net-$CI_TAG"
PG="pg-$CI_TAG"
MAIL="mail-$CI_TAG"
MAIL_IP="$PREFIX.5"
RUNNER_IP="$PREFIX.10"
RELAY_IP="$PREFIX.37"
RELAY="relay-$CI_TAG"
# The pin of scout/ops/ci/mail.sh. Python 3.12 slim.
PYTHON_IMAGE="$(sed -n 's/^PYTHON_IMAGE="\(.*\)"$/\1/p' "$(dirname "$0")/mail.sh" | head -1)"
# Colima shares only the home folder with the Docker VM. So the work folder is under $HOME.
WORK="${MAIL_TEST_WORK_BASE:-$HOME/.cache/scout-mail-tests}/$CI_TAG"
rm -rf "$WORK"
mkdir -p "$WORK"
WORK="$(cd "$WORK" && pwd)"
PG_PASSWORD="$(openssl rand -hex 16)"
STALWART_DB_PASSWORD="$(openssl rand -hex 24)"
STALWART_PASSWORD="$(openssl rand -hex 24)"
# Test token of the mock relay. It is not a real token.
STALWART_RELAY_SECRET="cfut$(openssl rand -hex 20)"
export STALWART_DB_PASSWORD STALWART_PASSWORD STALWART_RELAY_SECRET

cleanup() {
  docker rm -f -v "$MAIL" "$PG" "$RELAY" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT

[[ -n "$STALWART_IMAGE" && -n "$CLI_IMAGE" ]] || fail "The Stalwart pins are missing in apply-config.sh."
docker image inspect "$APP_IMAGE" >/dev/null 2>&1 ||
  fail "The image $APP_IMAGE does not exist. Build it with: docker build --target app -t $APP_IMAGE scout"

log "Make the internal network $NET ($PREFIX.0/24)."
docker network create --internal --subnet "$PREFIX.0/24" "$NET" >/dev/null

log "Start PostgreSQL ($PG)."
docker run -d --name "$PG" --platform "${PG_PLATFORM:-linux/amd64}" --network "$NET" --network-alias db \
  -e POSTGRES_PASSWORD="$PG_PASSWORD" "$POSTGIS_IMAGE" >/dev/null
for _ in $(seq 1 120); do
  docker exec "$PG" pg_isready -q -h 127.0.0.1 -U postgres 2>/dev/null && break
  sleep 1
done
docker exec "$PG" pg_isready -q -h 127.0.0.1 -U postgres || fail "PostgreSQL did not start."
docker exec "$PG" psql -X -q -U postgres -c "CREATE DATABASE scoutguide" >/dev/null
{
  printf '\\set stalwart_password %s\n\\set scout_db scoutguide\n' "$STALWART_DB_PASSWORD"
  cat "$SCOUT_DIR/ops/db/init/20-stalwart.sql"
} | docker exec -i "$PG" psql -X -q -U postgres -d postgres >/dev/null

mkdir -p "$WORK/etc" "$WORK/secrets" "$WORK/plan"
install -m 644 "$MAILCFG/config.json" "$WORK/etc/config.json"
chmod 755 "$WORK" "$WORK/etc" "$WORK/plan"

start_mail() {
  # Argument: recovery or normal. The one-time administrator exists in both modes.
  local extra=()
  [[ "$1" == "recovery" ]] && extra+=(-e STALWART_RECOVERY_MODE=1)
  docker rm -f -v "$MAIL" >/dev/null 2>&1 || true
  docker run -d --name "$MAIL" --network "$NET" --ip "$MAIL_IP" -v "$WORK/etc:/etc/stalwart:ro" \
    -e STALWART_DB_PASSWORD -e STALWART_RELAY_SECRET -e STALWART_RECOVERY_ADMIN="admin:$STALWART_PASSWORD" "${extra[@]}" \
    "$STALWART_IMAGE" >/dev/null
  for _ in $(seq 1 90); do
    docker exec "$MAIL" curl -sf -o /dev/null http://127.0.0.1:8080/healthz/live 2>/dev/null && return 0
    sleep 2
  done
  docker logs --tail 30 "$MAIL" >&2 || true
  fail "Stalwart did not start in $1 mode."
}

cli() {
  docker run --rm -i --network "$NET" -v "$WORK/plan:/work:ro" -w /work \
    -e STALWART_URL="http://$MAIL_IP:8080" -e STALWART_USER=admin -e STALWART_PASSWORD \
    "$CLI_IMAGE" --no-color "$@"
}

admin_jmap() {
  # POST the JMAP request on stdin as the one-time administrator.
  docker run --rm -i --network "$NET" -e STALWART_PASSWORD --entrypoint curl "$STALWART_IMAGE" -sS --fail-with-body \
    --variable %STALWART_PASSWORD --expand-user 'admin:{{STALWART_PASSWORD}}' \
    -H 'Content-Type: application/json' --data-binary @- "http://$MAIL_IP:8080/jmap/"
}

log "Start Stalwart in recovery mode and apply the domain and the four accounts."
start_mail recovery
sed -n '1,3p' "$MAILCFG/plan.ndjson.tmpl" |
  sed -e 's/@@DOMAIN@@/scoutguide.net/g' -e 's/@@HOSTNAME@@/mail.scoutguide.net/g' \
    -e 's/@@OWNER@@/owner/g' -e 's/@@WIFE@@/wife/g' >"$WORK/plan/plan.ndjson"
# M7a: the relay route and the route rule of the plan. The host is the mock relay of this test.
grep -E '"object":"(MtaRoute|MtaOutboundStrategy)"' "$MAILCFG/plan.ndjson.tmpl" |
  sed -e "s/\"host\":\"[^\"]*\"/\"host\":\"$RELAY_IP\"/" -e 's/"allowInvalidCerts":false/"allowInvalidCerts":true/' \
    -e 's/@@RELAY_USER_JSON@@/"api_token"/' \
    -e 's/@@RELAY_SECRET_JSON@@/{"@type":"EnvironmentVariable","variableName":"STALWART_RELAY_SECRET"}/' \
    >>"$WORK/plan/plan.ndjson"
[[ "$(grep -c "\"host\":\"$RELAY_IP\"" "$WORK/plan/plan.ndjson")" == "1" ]] || fail "The test plan has no relay route to the mock."
chmod 644 "$WORK/plan/plan.ndjson"
grep -q '@@' "$WORK/plan/plan.ndjson" && fail "The test plan has a placeholder with no value."
cli apply --file /work/plan.ndjson --quiet >&2

log "Start Stalwart in normal mode. Make one JMAP key for each account (allowed from $RUNNER_IP only)."
start_mail normal
keyfile="$WORK/secrets/mail_jmap_app"
umask 077
printf '# JMAP API keys of the M5a live check. Test values only.\n' >"$keyfile"
while IFS= read -r line; do
  id="$(sed -n 's/.*"id":"\([A-Za-z0-9]*\)".*/\1/p' <<<"$line")"
  name="$(sed -n 's/.*"emailAddress":"\([^"@]*\)@.*/\1/p' <<<"$line")"
  [[ -n "$id" && -n "$name" ]] || continue
  case "$name" in owner | wife | alerts | scout) ;; *) continue ;; esac
  result="$(printf '{"using":["urn:ietf:params:jmap:core","urn:stalwart:jmap"],"methodCalls":[["x:ApiKey/set",{"accountId":"%s","create":{"k1":{"description":"scout-app","permissions":{"@type":"Inherit"},"allowedIps":{"%s":true}}}},"0"]]}' "$id" "$RUNNER_IP" | admin_jmap)"
  secret="$(sed -n 's/.*"k1":{[^}]*"secret":"\(API_[^"]*\)".*/\1/p' <<<"$result")"
  [[ -n "$secret" ]] || fail "Stalwart did not make the key for the account $name."
  slot="$(tr 'a-z' 'A-Z' <<<"$name")"
  printf 'MAIL_JMAP_KEY_%s=%s\nMAIL_JMAP_ACCOUNT_%s=%s\n' "$slot" "$secret" "$slot" "$id" >>"$keyfile"
done < <(cli query Account --json | grep '"emailAddress":"')
umask 022
[[ "$(grep -c '^MAIL_JMAP_KEY_' "$keyfile")" == "4" ]] || fail "The key file does not have four keys."
# The runner image uses the user 10001. Give it read access to the test key file only.
chmod 755 "$WORK/secrets"
chmod 644 "$keyfile"

log "Run the live check in $APP_IMAGE at $RUNNER_IP."
docker run --rm --network "$NET" --ip "$RUNNER_IP" --read-only \
  -v "$SCOUT_DIR:/src:ro" -v "$WORK/secrets:/secrets:ro" \
  -e PYTHONPATH=/src -e PYTHONDONTWRITEBYTECODE=1 -e SCOUT_MAIL_JMAP_URL="http://$MAIL_IP:8080/jmap/" \
  --entrypoint python "$APP_IMAGE" /src/tests/mail/live_check.py /secrets/mail_jmap_app |
  tee "$WORK/live.log"
tail -1 "$WORK/live.log" | grep -qx 'LIVE PASS' || fail "The M5a live check failed. Read the LIVE FAIL line above."

if [[ -f "$SCOUT_DIR/tests/mail/live_send_check.py" ]]; then
  log "M7a: start the mock relay ($RELAY) at $RELAY_IP and run the live send check."
  [[ -n "$PYTHON_IMAGE" ]] || fail "The Python image pin is missing in mail.sh."
  mkdir -p "$WORK/relay/out"
  chmod 755 "$WORK/relay"
  chmod 777 "$WORK/relay/out"
  openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 1 -subj "/CN=mock-relay.test" \
    -addext "subjectAltName=DNS:mock-relay.test,IP:$RELAY_IP" \
    -keyout "$WORK/relay/relay.key" -out "$WORK/relay/relay.crt" >/dev/null 2>&1 || fail "openssl cannot make the mock certificate."
  chmod 644 "$WORK/relay/relay.key"
  MOCK_RELAY_TOKEN="$STALWART_RELAY_SECRET" docker run -d --name "$RELAY" --user "$(id -u):$(id -g)" \
    --network "$NET" --ip "$RELAY_IP" -e MOCK_RELAY_TOKEN \
    -v "$SCOUT_DIR/tests/mailrelay:/mock:ro" -v "$WORK/relay:/relay" \
    "$PYTHON_IMAGE" python -I /mock/mock_relay.py --port 465 --cert /relay/relay.crt --key /relay/relay.key \
    --out /relay/out --domain scoutguide.net >/dev/null || fail "The mock relay did not start."
  docker run --rm --network "$NET" --ip "$RUNNER_IP" --read-only \
    -v "$SCOUT_DIR:/src:ro" -v "$WORK/secrets:/secrets:ro" -v "$WORK/relay/out:/relay:ro" \
    -e PYTHONPATH=/src -e PYTHONDONTWRITEBYTECODE=1 -e SCOUT_MAIL_JMAP_URL="http://$MAIL_IP:8080/jmap/" \
    --entrypoint python "$APP_IMAGE" /src/tests/mail/live_send_check.py /secrets/mail_jmap_app /relay |
    tee "$WORK/live-send.log"
  tail -1 "$WORK/live-send.log" | grep -qx 'LIVE PASS' || {
    docker logs --tail 40 "$MAIL" >&2 || true
    fail "The M7a live send check failed. Read the LIVE FAIL line above."
  }
  if grep -rqF -- "$STALWART_RELAY_SECRET" "$WORK/live-send.log" "$WORK/live.log"; then
    fail "The relay token is in the output of a live check."
  fi
fi

log "Check that a key does not work from another address."
other="$(printf '{"using":["urn:ietf:params:jmap:core"],"methodCalls":[]}' |
  KEY="$(sed -n 's/^MAIL_JMAP_KEY_OWNER=//p' "$keyfile")" docker run --rm -i --network "$NET" --ip "$PREFIX.11" -e KEY \
    --entrypoint curl "$STALWART_IMAGE" -sS -o /dev/null -w '%{http_code}' --variable %KEY \
    --expand-header 'Authorization: Bearer {{KEY}}' -H 'Content-Type: application/json' --data-binary @- \
    "http://$MAIL_IP:8080/jmap/" || true)"
[[ "$other" == "401" || "$other" == "403" ]] || fail "The owner key worked from another address (HTTP $other)."
log "The M5a live check passed."
