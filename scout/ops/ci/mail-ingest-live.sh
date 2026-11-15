#!/usr/bin/env bash
# M3 live check: the mail ingest run against a real Stalwart server (work package M3).
#
# The script uses its own internal Docker network, so it does not collide with the fixed subnets of
# scout/ops/ci/mail.sh. It does these steps:
#   1. Start PostgreSQL (alias db) and Stalwart (the pinned image of apply-config.sh) on an internal network.
#   2. Apply the Domain and Account part of plan.ndjson.tmpl with the pinned stalwart-cli.
#   3. Make one JMAP API key for each account. Each key works only from the runner address.
#   4. Run scout/tests/mail/ingest_live_check.py in the app image at the runner address. That file applies
#      the Scout migrations and runs scout.mail.ingest.run_ingest() with the real SMTP delivery and the
#      real JMAP mailbox code. The R2 side is an in-memory store, so no request leaves the network.
# The network is internal. No container of this script can reach the internet.
# The server has the default settings of Stalwart, not the settings of apply-config.sh. The Junk rule and
# the Quarantine script are checks of scout/ops/ci/mail.sh (M1).
#
# Environment:
#   CI_TAG             Unique suffix for names. Default: m3-live-<process id>.
#   MAIL_INGEST_IMAGE  App image with the Python packages. Default: scout-app:m3.
#                      Build it first: docker build --target app -t scout-app:m3 scout
#   MAIL_INGEST_SUBNET Subnet prefix of the test network (a /24 is used). Default: 10.231.74.
#   MAIL_TEST_WORK_BASE  Work folder base. Default: $HOME/.cache/scout-mail-tests (Colima shares $HOME only).
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

CI_TAG="$(tr 'A-Z_' 'a-z-' <<<"${CI_TAG:-m3-live-$$}")"
APP_IMAGE="${MAIL_INGEST_IMAGE:-scout-app:m3}"
PREFIX="${MAIL_INGEST_SUBNET:-10.231.74}"
MAILCFG="$SCOUT_DIR/ops/mail/stalwart"
STALWART_IMAGE="$(grep -oE 'stalwartlabs/stalwart:v[0-9.]+@sha256:[0-9a-f]{64}' "$MAILCFG/apply-config.sh" | head -1)"
CLI_IMAGE="$(grep -oE 'stalwartlabs/cli:[0-9.]+@sha256:[0-9a-f]{64}' "$MAILCFG/apply-config.sh" | head -1)"
NET="net-$CI_TAG"
PG="pg-$CI_TAG"
MAIL="mail-$CI_TAG"
MAIL_IP="$PREFIX.5"
RUNNER_IP="$PREFIX.10"
# Colima shares only the home folder with the Docker VM. So the work folder is under $HOME.
WORK="${MAIL_TEST_WORK_BASE:-$HOME/.cache/scout-mail-tests}/$CI_TAG"
rm -rf "$WORK"
mkdir -p "$WORK"
WORK="$(cd "$WORK" && pwd)"
PG_PASSWORD="$(openssl rand -hex 16)"
STALWART_DB_PASSWORD="$(openssl rand -hex 24)"
STALWART_PASSWORD="$(openssl rand -hex 24)"
export STALWART_DB_PASSWORD STALWART_PASSWORD

cleanup() {
  docker rm -f -v "$MAIL" "$PG" >/dev/null 2>&1 || true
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
    -e STALWART_DB_PASSWORD -e STALWART_RECOVERY_ADMIN="admin:$STALWART_PASSWORD" "${extra[@]}" \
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
chmod 644 "$WORK/plan/plan.ndjson"
grep -q '@@' "$WORK/plan/plan.ndjson" && fail "The test plan has a placeholder with no value."
cli apply --file /work/plan.ndjson --quiet >&2

log "Start Stalwart in normal mode. Make one JMAP key for each account (allowed from $RUNNER_IP only)."
start_mail normal
keyfile="$WORK/secrets/mail_jmap_worker"
umask 077
printf '# JMAP API keys of the M3 live check. Test values only.\n' >"$keyfile"
while IFS= read -r line; do
  id="$(sed -n 's/.*"id":"\([A-Za-z0-9]*\)".*/\1/p' <<<"$line")"
  name="$(sed -n 's/.*"emailAddress":"\([^"@]*\)@.*/\1/p' <<<"$line")"
  [[ -n "$id" && -n "$name" ]] || continue
  case "$name" in owner | wife | alerts | scout) ;; *) continue ;; esac
  result="$(printf '{"using":["urn:ietf:params:jmap:core","urn:stalwart:jmap"],"methodCalls":[["x:ApiKey/set",{"accountId":"%s","create":{"k1":{"description":"scout-worker","permissions":{"@type":"Inherit"},"allowedIps":{"%s":true}}}},"0"]]}' "$id" "$RUNNER_IP" | admin_jmap)"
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
docker run --rm --network "$NET" --ip "$RUNNER_IP" --read-only --tmpfs /tmp \
  -v "$SCOUT_DIR:/src:ro" -v "$WORK/secrets:/secrets:ro" \
  -e PYTHONPATH=/src -e PYTHONDONTWRITEBYTECODE=1 \
  -e SCOUT_MAIL_INGEST_JMAP_URL="http://$MAIL_IP:8080/jmap/" -e SCOUT_MAIL_SMTP_HOST="$MAIL_IP" \
  -e LIVE_PG_HOST=db -e LIVE_PG_PASSWORD="$PG_PASSWORD" \
  --entrypoint python "$APP_IMAGE" /src/tests/mail/ingest_live_check.py /secrets/mail_jmap_worker |
  tee "$WORK/live.log"
tail -1 "$WORK/live.log" | grep -qx 'LIVE PASS' || {
  docker logs --tail 60 "$MAIL" >&2 || true
  fail "The M3 live check failed. Read the LIVE FAIL line above."
}
log "The M3 live check passed."
