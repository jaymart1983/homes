#!/usr/bin/env bash
# Apply each Stalwart setting of the Scout mail server (work package M1, subsystem-mail.md section 8).
#
# Usage:
#   apply-config.sh            Apply all settings. Print whether the settings changed.
#   apply-config.sh --render   Print the rendered plan to stdout. Change nothing.
#
# The script is idempotent. A second run with the same mail.env changes no setting.
# The mail container is off for about one minute while the script runs. Inbound mail waits in R2.
#
# Steps:
#   1. Read mail.env. Check each value.
#   2. Create or update the database role "stalwart" and the database "stalwart" (scout/ops/db/init/20-stalwart.sql).
#   3. Write config.json (data store settings only, no secret) to $SCOUT_MAIL_DIR/etc/.
#   4. Stop the mail service. Start Stalwart in recovery mode with a random one-time administrator.
#      Recovery mode runs no mail service.
#   5. Take a snapshot. Apply plan.ndjson.tmpl with stalwart-cli. Take a second snapshot. Compare.
#   6. Start Stalwart in normal mode, still with the one-time administrator. Then:
#      disable the ASN download, load the pinned spam rule set if it is missing, disable each DNS
#      blocklist and each HTTP list of the rule set, reload the settings, install the Sieve script of
#      alerts@, and make the JMAP API keys of app and worker if a key file is missing or if a key of
#      the file does not exist in Stalwart.
#   7. Start the mail service with compose. The one-time administrator is gone after this step.
#
# The one-time administrator exists only while the script runs. No permanent administrator account exists.
# The script never prints a secret.
set -euo pipefail
SCRIPT_NAME="mail-config"
# shellcheck source=../../lib/common.sh
source "$(dirname "$0")/../../lib/common.sh"

HERE="$(cd "$(dirname "$0")" && pwd)"

# Pinned images. Each one is 14 days old or more on 2026-11-14.
# Keep STALWART_IMAGE equal to the default image of the service "mail" in scout/ops/compose.yml.
STALWART_IMAGE="stalwartlabs/stalwart:v1.0.1@sha256:b9da4df8b4efc06bc926dd6e990bdeb0ad7b9261a7c3893d74b0461a00bb389b"
STALWART_CLI_IMAGE="stalwartlabs/cli:1.0.14@sha256:5b70732cb69cdab3ff0894c501544cf0bfa180fa75bcd0eeba4eebe04c1064e1"
# Spam rule set v3.0.3 (2026-10-25). The server loads it from GitHub one time.
SPAM_RULES_URL="https://github.com/stalwartlabs/spam-filter/releases/download/v3.0.3/spam-filter-rules.json.gz"

# Fixed addresses. Keep them equal to the networks section of scout/ops/compose.yml.
# scout/ops/ci/mail.sh compares the two files.
MAIL_APP_IP="172.30.240.2"
APP_IP="172.30.240.3"
MAIL_INGEST_IP="172.30.240.18"
WORKER_IP="172.30.240.19"

# The object types that the settings check compares before and after the plan.
SNAPSHOT_TYPES=(Domain Account SystemSettings NetworkListener SieveSystemScript MtaStageConnect SenderAuth
  MtaRoute MtaOutboundStrategy DmarcReportSettings TlsReportSettings DkimReportSettings SpfReportSettings
  DnsResolver SpamSettings SpamPyzor SpamRule SpamTag Email Cache DataRetention Application AllowedIp Tracer)
SNAPSHOT_UNRESOLVED="PublicKey,Certificate,AcmeProvider,DnsServer,Directory,Tenant,AiModel,Role"

# Python code that prints a snapshot in a fixed order. The app image runs it with no network.
# shellcheck disable=SC2016
NORMALIZE_PY='import json, sys
rows = []
for line in sys.stdin:
    line = line.strip()
    if line.startswith("{"):
        rows.append(json.dumps(json.loads(line), sort_keys=True))
print("\n".join(sorted(rows)))'

mode="apply"
case "${1:-}" in
  "") ;;
  --render) mode="render" ;;
  *) die "Unknown option '$1'. Use no option or --render." ;;
esac

load_host_env
SCOUT_MAIL_DIR="${SCOUT_MAIL_DIR:-/mnt/user/appdata/scout/mail}"
NET_APP="${SCOUT_COMPOSE_PROJECT}_mail-app"
CFG_CTR="${SCOUT_COMPOSE_PROJECT}-mail-config"

# ---------------------------------------------------------------- 1. mail.env
env_value() {
  # Print the value of key $1 in mail.env. Do not run the file as code.
  local line
  line="$(grep -E "^$1=" "$SCOUT_ENV_DIR/mail.env" | tail -1 || true)"
  line="${line#*=}"
  line="${line%\"}"
  printf '%s' "${line#\"}"
}

[[ -f "$SCOUT_ENV_DIR/mail.env" ]] || die "The file $SCOUT_ENV_DIR/mail.env is missing. Copy it from scout/ops/env/mail.env.example."
MAIL_DOMAIN="$(env_value MAIL_DOMAIN)"
MAIL_HOSTNAME="$(env_value MAIL_HOSTNAME)"
MAIL_OWNER_NAME="$(env_value MAIL_OWNER_NAME)"
MAIL_WIFE_NAME="$(env_value MAIL_WIFE_NAME)"
MAIL_RELAY_USER="$(env_value MAIL_RELAY_USER)"
MAIL_HOSTNAME="${MAIL_HOSTNAME:-mail.$MAIL_DOMAIN}"

[[ "$MAIL_DOMAIN" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$ ]] ||
  die "MAIL_DOMAIN in mail.env must be a lower-case domain name, for example scoutguide.net."
[[ "$MAIL_HOSTNAME" =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$ ]] || die "MAIL_HOSTNAME in mail.env is not a valid host name."
for name in "$MAIL_OWNER_NAME" "$MAIL_WIFE_NAME"; do
  [[ "$name" =~ ^[a-z0-9]([a-z0-9._-]{0,62}[a-z0-9])?$ ]] ||
    die "MAIL_OWNER_NAME and MAIL_WIFE_NAME in mail.env must be lower-case local parts, for example jason."
  case "$name" in
    alerts | scout | postmaster | abuse | dmarc) die "The account name '$name' is reserved. Use another name." ;;
  esac
done
[[ "$MAIL_OWNER_NAME" != "$MAIL_WIFE_NAME" ]] || die "MAIL_OWNER_NAME and MAIL_WIFE_NAME must be different."
# Relay credentials (work package M4). Cloudflare Email Sending accepts only the user name "api_token".
# The password is a Cloudflare API token with the permission "Email Sending: Edit".
# The route has credentials only when STALWART_RELAY_SECRET has a value. The script never prints the token.
RELAY_SECRET_SET="no"
relay_secret_value="$(env_value STALWART_RELAY_SECRET)"
if [[ -n "$relay_secret_value" ]]; then
  [[ "$relay_secret_value" =~ ^[A-Za-z0-9._~+/=-]{20,}$ ]] ||
    die "STALWART_RELAY_SECRET in mail.env must be a Cloudflare API token: 20 or more characters, no space and no quote."
  RELAY_SECRET_SET="yes"
  MAIL_RELAY_USER="${MAIL_RELAY_USER:-api_token}"
fi
unset relay_secret_value
if [[ -n "$MAIL_RELAY_USER" ]]; then
  [[ "$RELAY_SECRET_SET" == "yes" ]] || die "MAIL_RELAY_USER is set, but STALWART_RELAY_SECRET in mail.env is empty."
  [[ "$MAIL_RELAY_USER" == "api_token" ]] ||
    die "MAIL_RELAY_USER in mail.env must be api_token (Cloudflare Email Sending). Or leave it empty."
fi

# ---------------------------------------------------------------- plan
json_escape() {
  # Print stdin as the content of a JSON string.
  local s
  s="$(cat)"
  s="${s//\\/\\\\}"
  s="${s//\"/\\\"}"
  s="${s//$'\t'/\\t}"
  s="${s//$'\r'/}"
  s="${s//$'\n'/\\n}"
  printf '%s' "$s"
}

render_plan() {
  local t sieve relay_user relay_secret
  sieve="$(sed "s/@@WORKER_IP@@/$WORKER_IP/g" "$HERE/connect.sieve" | json_escape)"
  if [[ -n "$MAIL_RELAY_USER" ]]; then
    relay_user="\"$MAIL_RELAY_USER\""
    relay_secret='{"@type":"EnvironmentVariable","variableName":"STALWART_RELAY_SECRET"}'
  else
    relay_user="null"
    relay_secret='{"@type":"None"}'
  fi
  t="$(cat "$HERE/plan.ndjson.tmpl")"
  t="${t//@@CONNECT_SIEVE@@/$sieve}"
  t="${t//@@DOMAIN@@/$MAIL_DOMAIN}"
  t="${t//@@HOSTNAME@@/$MAIL_HOSTNAME}"
  t="${t//@@OWNER@@/$MAIL_OWNER_NAME}"
  t="${t//@@WIFE@@/$MAIL_WIFE_NAME}"
  t="${t//@@MAIL_APP_IP@@/$MAIL_APP_IP}"
  t="${t//@@MAIL_INGEST_IP@@/$MAIL_INGEST_IP}"
  t="${t//@@APP_IP@@/$APP_IP}"
  t="${t//@@WORKER_IP@@/$WORKER_IP}"
  t="${t//@@RELAY_USER_JSON@@/$relay_user}"
  t="${t//@@RELAY_SECRET_JSON@@/$relay_secret}"
  t="${t//@@SPAM_RULES_URL@@/$SPAM_RULES_URL}"
  [[ "$t" != *"@@"* ]] || die "The plan has a placeholder with no value."
  printf '%s\n' "$t"
}

if [[ "$mode" == "render" ]]; then
  render_plan
  exit 0
fi

try_lock || die "$LOCK_ERROR"

DB_PASSWORD="$(env_value STALWART_DB_PASSWORD)"
[[ "$DB_PASSWORD" =~ ^[A-Za-z0-9+/=_-]{24,}$ ]] ||
  die "STALWART_DB_PASSWORD in mail.env must have 24 or more characters from A-Z, a-z, 0-9, +, /, =, _ and -. Make one with: openssl rand -hex 24"

work="$(mktemp -d "${TMPDIR:-/tmp}/scout-mail-config.XXXXXX")"
on_exit "rm -rf '$work'"
chmod 755 "$work"
render_plan >"$work/plan.ndjson"
chmod 644 "$work/plan.ndjson"
cp "$HERE/quarantine.sieve" "$work/quarantine.sieve"
chmod 644 "$work/quarantine.sieve"

# A random password for the one-time administrator. Only the containers of this run get it.
STALWART_PASSWORD="$(openssl rand -hex 24)"
export STALWART_PASSWORD

# ---------------------------------------------------------------- helpers
app_image() {
  local img="${SCOUT_APP_IMAGE:-}"
  if [[ -z "$img" && -f "$SCOUT_STATE_DIR/release.env" ]]; then
    img="$(sed -n 's/^SCOUT_APP_IMAGE=//p' "$SCOUT_STATE_DIR/release.env" | tail -1)"
  fi
  [[ -n "$img" ]] || die "No app image is known. Run deploy.sh one time first."
  printf '%s\n' "$img"
}

cli() {
  # Run stalwart-cli against the one-time administrator. The password comes from the environment only.
  docker run --rm -i --network "$NET_APP" -v "$work:/work:ro" -w /work \
    -e STALWART_URL="http://$MAIL_APP_IP:8080" -e STALWART_USER=admin -e STALWART_PASSWORD \
    "$STALWART_CLI_IMAGE" --no-color "$@"
}

jmap() {
  # POST the JMAP request on stdin as the one-time administrator. Argument: the URL path.
  # The password goes to curl through an environment variable, not through the command line.
  docker run --rm -i --network "$NET_APP" -v "$work:/work:ro" -e STALWART_PASSWORD \
    --entrypoint curl "$STALWART_IMAGE" -sS --fail-with-body \
    --variable %STALWART_PASSWORD --expand-user 'admin:{{STALWART_PASSWORD}}' \
    -H 'Content-Type: application/json' --data-binary @- "http://$MAIL_APP_IP:8080${1:-/jmap/}"
}

normalize() {
  docker run --rm -i --network none --entrypoint python "$(app_image)" -I -c "$NORMALIZE_PY"
}

snapshot() {
  cli snapshot --quiet --allow-unresolved "$SNAPSHOT_UNRESOLVED" "${SNAPSHOT_TYPES[@]}" | normalize
}

stop_config_ctr() {
  docker rm -f "$CFG_CTR" >/dev/null 2>&1 || true
}

start_config_ctr() {
  # Start the mail service as a one-off container. Argument: recovery or normal.
  local extra=()
  [[ "$1" == "recovery" ]] && extra+=(-e STALWART_RECOVERY_MODE=1)
  stop_config_ctr
  dc run -d --rm --no-deps --name "$CFG_CTR" -e STALWART_RECOVERY_ADMIN="admin:$STALWART_PASSWORD" "${extra[@]}" mail >/dev/null
  local i
  for i in $(seq 1 60); do
    if docker exec "$CFG_CTR" curl -sf -o /dev/null "http://$MAIL_APP_IP:8080/healthz/live" 2>/dev/null ||
      docker exec "$CFG_CTR" curl -sf -o /dev/null "http://127.0.0.1:8080/healthz/live" 2>/dev/null; then
      return 0
    fi
    sleep 2
  done
  docker logs --tail 30 "$CFG_CTR" >&2 || true
  die "Stalwart did not start in $1 mode in 120 seconds. Read the log lines above."
}

ids_of() {
  # Read NDJSON objects on stdin. Print the id of each object whose line contains the text $1.
  grep -F -- "$1" | sed -n 's/.*"id":"\([A-Za-z0-9]*\)".*/\1/p' || true
}

# ---------------------------------------------------------------- 2. database
log "Create or update the database role and the database stalwart."
{
  printf '\\set stalwart_password %s\n' "$DB_PASSWORD"
  printf '\\set scout_db %s\n' "$SCOUT_DB_NAME"
  cat "$OPS_DIR/db/init/20-stalwart.sql"
} | db_psql postgres >/dev/null

# ---------------------------------------------------------------- 3. config.json
log "Write config.json to $SCOUT_MAIL_DIR/etc."
mkdir -p "$SCOUT_MAIL_DIR/etc"
chmod 755 "$SCOUT_MAIL_DIR" "$SCOUT_MAIL_DIR/etc"
install -m 644 "$HERE/config.json" "$SCOUT_MAIL_DIR/etc/config.json"

# ---------------------------------------------------------------- 4. recovery mode
on_exit stop_config_ctr
# shellcheck disable=SC2034
finished="no"
on_exit '[[ "$finished" == "yes" ]] || log "The script stopped early. Start the mail service with: dc.sh up -d mail"'
log "Stop the mail service. Start Stalwart in recovery mode."
dc rm -s -f mail >/dev/null 2>&1 || true
start_config_ctr recovery

# ---------------------------------------------------------------- 5. plan
log "Apply the plan."
snapshot >"$work/before.txt"
cli apply --file /work/plan.ndjson --quiet >&2
snapshot >"$work/after.txt"
if cmp -s "$work/before.txt" "$work/after.txt"; then
  settings_changed="no"
else
  settings_changed="yes"
  log "The plan changed the settings."
fi

# ---------------------------------------------------------------- 6. normal mode
log "Start Stalwart in normal mode for the account steps."
stop_config_ctr
start_config_ctr normal

cli update Asn --json '{"@type":"Disabled"}' >/dev/null

rule_count() { cli query SpamRule --json | grep -c '"name":"STWT_' || true; }
rule_state() {
  # Print the number of objects of each rule-set type. The rule set stores them one type after the other.
  local t
  for t in SpamRule SpamDnsblServer HttpLookup; do
    printf '%s=%s ' "$t" "$(cli query "$t" --json | grep -c '"id"' || true)"
  done
}
rules="$(rule_count)"
if [[ "$rules" -eq 0 ]]; then
  log "The spam rule set is missing. Load $SPAM_RULES_URL. This needs the GitHub window of mail-egress.sh."
  cli create Task/SpamFilterMaintenance --field maintenanceType=updateRules \
    --field "status={\"@type\":\"Pending\",\"due\":\"$(date -u +%Y-%m-%dT%H:%M:%SZ)\"}" >/dev/null
  # Wait until the rules exist and the counts stay the same for two checks in sequence.
  last=""
  for _ in $(seq 1 60); do
    sleep 2
    rules="$(rule_count)"
    [[ "$rules" -gt 0 ]] || continue
    state="$(rule_state)"
    [[ "$state" == "$last" && "$state" != *"HttpLookup=0 "* ]] && break
    last="$state"
  done
  log "Rule set state: $(rule_state)"
fi
if [[ "$rules" -eq 0 ]]; then
  log "WARNING: the spam rule set did not load. Open the GitHub window (mail-egress.sh --github-window) and run this script again."
fi

# The rule set adds DNS blocklists and HTTP lists. The mail container must not contact these hosts.
for type in SpamDnsblServer HttpLookup; do
  for id in $(cli query "$type" --json | ids_of '"enable":true'); do
    cli update "$type" "$id" --field enable=false >/dev/null
    log "Disabled $type $id of the rule set."
    settings_changed="yes"
  done
done
cli create Action/ReloadSettings --json '{}' >/dev/null

# The Sieve script of alerts@. It files alert=quarantine into the folder Quarantine.
alerts_id="$(cli query Account --json | ids_of '"emailAddress":"alerts@')"
[[ -n "$alerts_id" ]] || die "The account alerts@$MAIL_DOMAIN does not exist after the plan."
scripts="$(printf '{"using":["urn:ietf:params:jmap:core","urn:ietf:params:jmap:sieve"],"methodCalls":[["SieveScript/get",{"accountId":"%s","properties":["name","blobId","isActive"]},"0"]]}' "$alerts_id" | jmap)"
current_blob="$(grep -o '{[^{}]*"name":"scout-quarantine"[^{}]*}' <<<"$scripts" | sed -n 's/.*"blobId":"\([^"]*\)".*/\1/p' | head -1 || true)"
current_id="$(grep -o '{[^{}]*"name":"scout-quarantine"[^{}]*}' <<<"$scripts" | sed -n 's/.*"id":"\([^"]*\)".*/\1/p' | head -1 || true)"
sieve_same="no"
if [[ -n "$current_blob" ]]; then
  docker run --rm --network "$NET_APP" -e STALWART_PASSWORD --entrypoint curl "$STALWART_IMAGE" -sS --fail \
    --variable %STALWART_PASSWORD --expand-user 'admin:{{STALWART_PASSWORD}}' \
    "http://$MAIL_APP_IP:8080/jmap/download/$alerts_id/$current_blob/script.sieve" >"$work/current.sieve" || true
  cmp -s "$work/current.sieve" "$work/quarantine.sieve" && grep -q '"isActive":true' <<<"$(grep -o '{[^{}]*"name":"scout-quarantine"[^{}]*}' <<<"$scripts")" && sieve_same="yes"
fi
if [[ "$sieve_same" == "no" ]]; then
  log "Install the Sieve script scout-quarantine for alerts@."
  upload="$(docker run --rm --network "$NET_APP" -v "$work:/work:ro" -e STALWART_PASSWORD --entrypoint curl "$STALWART_IMAGE" -sS --fail-with-body \
    --variable %STALWART_PASSWORD --expand-user 'admin:{{STALWART_PASSWORD}}' \
    -H 'Content-Type: application/sieve' --data-binary @/work/quarantine.sieve "http://$MAIL_APP_IP:8080/jmap/upload/$alerts_id/")"
  blob="$(sed -n 's/.*"blobId":"\([^"]*\)".*/\1/p' <<<"$upload")"
  [[ -n "$blob" ]] || die "The upload of the Sieve script failed."
  destroy=""
  [[ -n "$current_id" ]] && destroy=",\"destroy\":[\"$current_id\"]"
  result="$(printf '{"using":["urn:ietf:params:jmap:core","urn:ietf:params:jmap:sieve"],"methodCalls":[["SieveScript/set",{"accountId":"%s"%s,"create":{"s1":{"name":"scout-quarantine","blobId":"%s"}},"onSuccessActivateScript":"#s1"},"0"]]}' "$alerts_id" "$destroy" "$blob" | jmap)"
  grep -q '"created":{"s1"' <<<"$result" || die "The Sieve script was not saved: $(sed 's/API_[A-Za-z0-9_-]*/API_<hidden>/g' <<<"$result" | head -c 400)"
  settings_changed="yes"
fi

# JMAP API keys. One key for each account and each container. A key works only from the fixed
# address of its container. The script keeps a key file only when each key of the file exists in Stalwart.
# Stalwart never shows a secret again. So the file holds one marker line for each key:
#   # key <ROLE> id=<key id> created=<creation time>
# The marker is not secret. If the marker differs from the key in Stalwart, the file is from another
# database (a lost database, or a restore of an older dump), and the script makes new keys.
role_of() {
  # Print the role of the account name $1. Print nothing for an unknown name.
  case "$1" in
    "$MAIL_OWNER_NAME") printf 'OWNER' ;;
    "$MAIL_WIFE_NAME") printf 'WIFE' ;;
    alerts) printf 'ALERTS' ;;
    scout) printf 'SCOUT' ;;
  esac
}

key_marker() {
  # Print "id=<id> created=<time>" of the key scout-$2 of account $1.
  # Print nothing if the account does not have exactly one such key.
  # Return 2 if the JMAP call fails. A failed call must not cause new keys.
  local keys objs
  keys="$(printf '{"using":["urn:ietf:params:jmap:core","urn:stalwart:jmap"],"methodCalls":[["x:ApiKey/get",{"accountId":"%s","properties":["description","createdAt"]},"0"]]}' "$1" | jmap)" || return 2
  grep -q '"x:ApiKey/get"' <<<"$keys" || return 2
  objs="$(grep -o '{[^{}]*"description":"scout-'"$2"'"[^{}]*}' <<<"$keys" || true)"
  [[ -n "$objs" && "$(grep -c . <<<"$objs")" == "1" ]] || return 0
  printf 'id=%s created=%s\n' "$(sed -n 's/.*"id":"\([^"]*\)".*/\1/p' <<<"$objs")" \
    "$(sed -n 's/.*"createdAt":"\([^"]*\)".*/\1/p' <<<"$objs")"
}

keys_current() {
  # True if the key file $2 of container $1 agrees with Stalwart for each of the four accounts.
  # On a difference, log the reason and return 1.
  local ctr="$1" file="$2" line id name acc marker want seen=0 add=""
  while IFS= read -r line; do
    id="$(sed -n 's/.*"id":"\([A-Za-z0-9]*\)".*/\1/p' <<<"$line")"
    name="$(sed -n 's/.*"emailAddress":"\([^"@]*\)@.*/\1/p' <<<"$line")"
    acc="$(role_of "$name")"
    [[ -n "$id" && -n "$acc" ]] || continue
    seen=$((seen + 1))
    if ! grep -qx "MAIL_JMAP_ACCOUNT_$acc=$id" "$file" || ! grep -q "^MAIL_JMAP_KEY_$acc=API_" "$file"; then
      log "The key file $file has no key for the account $name with the ID $id."
      return 1
    fi
    marker="$(key_marker "$id" "$ctr")" || die "The JMAP call x:ApiKey/get for the account $name failed. The script keeps the key file $file. Run the script again."
    if [[ -z "$marker" ]]; then
      log "Stalwart does not have exactly one key scout-$ctr for the account $name."
      return 1
    fi
    want="$(sed -n "s/^# key $acc //p" "$file" | tail -1)"
    if [[ -z "$want" ]]; then
      # A file of an older version of this script has no marker. Record the key that Stalwart has now.
      add+="# key $acc $marker"$'\n'
    elif [[ "$want" != "$marker" ]]; then
      log "The key scout-$ctr of the account $name in Stalwart is not the key of the file $file. The key ID or the creation time differs."
      return 1
    fi
  done < <(cli query Account --json | grep '"emailAddress":"')
  if [[ $seen -ne 4 ]]; then
    log "Stalwart has $seen of the four accounts. The key file $file cannot be checked."
    return 1
  fi
  if [[ -n "$add" ]]; then
    printf '%s' "$add" >>"$file"
    log "Added the key markers to the file $file."
  fi
  return 0
}

make_keys() {
  local ctr="$1" ip="$2" file="$SCOUT_SECRETS_DIR/mail_jmap_$1" tmp acc id name result keys secret destroy marker replaced="no"
  if [[ -s "$file" ]]; then
    if keys_current "$ctr" "$file"; then
      log "The key file $file exists and its keys exist in Stalwart. Keep the keys of $ctr."
      return 0
    fi
    log "The keys of the file $file do not work with this database. Remove the file and make new keys."
    rm -f "$file"
    replaced="yes"
  fi
  log "Make new JMAP API keys for $ctr."
  mkdir -p "$SCOUT_SECRETS_DIR"
  tmp="$(mktemp "$SCOUT_SECRETS_DIR/.mail_jmap_$ctr.XXXXXX")"
  chmod 600 "$tmp"
  on_exit "rm -f '$tmp'"
  printf '# JMAP API keys of the %s container. Written by apply-config.sh. Do not edit.\n' "$ctr" >>"$tmp"
  while IFS= read -r line; do
    id="$(sed -n 's/.*"id":"\([A-Za-z0-9]*\)".*/\1/p' <<<"$line")"
    name="$(sed -n 's/.*"emailAddress":"\([^"@]*\)@.*/\1/p' <<<"$line")"
    [[ -n "$id" && -n "$name" ]] || continue
    # Remove the old keys of this container in this account. Then make one new key.
    keys="$(printf '{"using":["urn:ietf:params:jmap:core","urn:stalwart:jmap"],"methodCalls":[["x:ApiKey/get",{"accountId":"%s","properties":["description"]},"0"]]}' "$id" | jmap)"
    destroy="$(grep -o '{[^{}]*"description":"scout-'"$ctr"'"[^{}]*}' <<<"$keys" | sed -n 's/.*"id":"\([^"]*\)".*/"\1"/p' | paste -sd, - || true)"
    result="$(printf '{"using":["urn:ietf:params:jmap:core","urn:stalwart:jmap"],"methodCalls":[["x:ApiKey/set",{"accountId":"%s","destroy":[%s],"create":{"k1":{"description":"scout-%s","permissions":{"@type":"Inherit"},"allowedIps":{"%s":true}}}},"0"]]}' "$id" "$destroy" "$ctr" "$ip" | jmap)"
    secret="$(sed -n 's/.*"k1":{[^}]*"secret":"\(API_[^"]*\)".*/\1/p' <<<"$result")"
    [[ -n "$secret" ]] || die "Stalwart did not make the key of $ctr for the account $name."
    # The key names use the role of the account, so that the app needs no account name.
    acc="$(role_of "$name")"
    [[ -n "$acc" ]] || continue
    marker="$(key_marker "$id" "$ctr")" || die "The JMAP call x:ApiKey/get for the account $name failed after the new key was made."
    [[ -n "$marker" ]] || die "Stalwart does not list the new key of $ctr for the account $name."
    printf 'MAIL_JMAP_KEY_%s=%s\n' "$acc" "$secret" >>"$tmp"
    # The account id is not secret. M3 and M5a need it for each JMAP call.
    printf 'MAIL_JMAP_ACCOUNT_%s=%s\n' "$acc" "$id" >>"$tmp"
    # The marker is not secret. keys_current reads it at the next run.
    printf '# key %s %s\n' "$acc" "$marker" >>"$tmp"
  done < <(cli query Account --json | grep '"emailAddress":"')
  mv "$tmp" "$file"
  settings_changed="yes"
  if [[ "$replaced" == "yes" ]]; then
    if [[ "$ctr" == "app" ]]; then
      log "WARNING: the app has old keys. Run import-keys again (scout/ops/runbooks/mail-api.md)."
    else
      log "WARNING: the worker has old keys. Write the MAIL_JMAP lines of $file into worker.env and start the worker again (scout/ops/runbooks/mail-ingest.md)."
    fi
  fi
}
make_keys app "$APP_IP"
make_keys worker "$WORKER_IP"

# ---------------------------------------------------------------- 7. compose
log "Start the mail service with compose."
stop_config_ctr
dc up -d --no-deps mail >/dev/null
wait_healthy mail 120 || die "The mail service is not healthy. Read: dc.sh logs --tail 100 mail"
# shellcheck disable=SC2034 # The exit hook reads it.
finished="yes"
log "Settings changed: $settings_changed. Spam rules of the rule set: $rules."
printf 'settings_changed=%s\n' "$settings_changed"
