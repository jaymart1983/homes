#!/usr/bin/env bash
# Send one test message through Stalwart and the outbound relay (work package M4).
# The owner uses it for the tests T4 and T5 and for the bounce check. scout/ops/ci/mail.sh uses it with a mock relay.
#
# Usage (as root on the Unraid host):
#   send-test.sh --to ADDRESS [--subject TEXT] [--role OWNER|WIFE|SCOUT]
#
# The script sends the message with JMAP (Email/set and EmailSubmission/set), as the Scout app does.
# It uses the JMAP key of the app container (file mail_jmap_app in SCOUT_SECRETS_DIR).
# The key works only from the app address 172.30.240.3. So curl runs in a one-off container with that address.
# Stop the app container first (dc.sh stop app). Start it again after the test (dc.sh up -d app).
#
# Output: one line "sent subject=<subject> email=<id> submission=<id>". The script never prints a key.
set -euo pipefail
SCRIPT_NAME="mail-send-test"
# shellcheck source=../../lib/common.sh
source "$(dirname "$0")/../../lib/common.sh"

HERE="$(cd "$(dirname "$0")" && pwd)"
APP_IP="172.30.240.3"
MAIL_APP_IP="172.30.240.2"

to=""
subject="Scout relay test $(date -u +%Y-%m-%dT%H:%M:%SZ)"
role="OWNER"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --to) to="${2:-}"; shift 2 ;;
    --subject) subject="${2:-}"; shift 2 ;;
    --role) role="${2:-}"; shift 2 ;;
    *) die "Unknown option '$1'. Use --to, --subject and --role." ;;
  esac
done
[[ "$to" =~ ^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$ ]] || die "Give one recipient address with --to."
[[ "$role" =~ ^(OWNER|WIFE|SCOUT)$ ]] || die "The role must be OWNER, WIFE or SCOUT."
[[ "$subject" != *[$'\r\n']* ]] || die "The subject must be one line."

load_host_env
NET_APP="${SCOUT_COMPOSE_PROJECT}_mail-app"
KEY_FILE="$SCOUT_SECRETS_DIR/mail_jmap_app"
[[ -s "$KEY_FILE" ]] || die "The key file $KEY_FILE is missing. Run apply-config.sh first."
STALWART_IMAGE="$(grep -oE 'stalwartlabs/stalwart:v[0-9.]+@sha256:[0-9a-f]{64}' "$HERE/../stalwart/apply-config.sh" | head -1)"
[[ -n "$STALWART_IMAGE" ]] || die "No Stalwart image pin was found in apply-config.sh."

KEY="$(sed -n "s/^MAIL_JMAP_KEY_${role}=//p" "$KEY_FILE")"
ACC="$(sed -n "s/^MAIL_JMAP_ACCOUNT_${role}=//p" "$KEY_FILE")"
[[ -n "$KEY" && "$ACC" =~ ^[A-Za-z0-9]+$ ]] || die "The key file has no key or no account for the role $role."
export KEY

# The sender address of the role. apply-config.sh makes the accounts from the same mail.env values.
env_value() {
  # Print the value of key $1 in mail.env, as apply-config.sh reads it. Do not run the file as code.
  local line
  line="$(grep -E "^$1=" "$SCOUT_ENV_DIR/mail.env" 2>/dev/null | tail -1 || true)"
  line="${line#*=}"
  line="${line%\"}"
  printf '%s' "${line#\"}"
}
domain="$(env_value MAIL_DOMAIN)"
case "$role" in
  OWNER) local_part="$(env_value MAIL_OWNER_NAME)" ;;
  WIFE) local_part="$(env_value MAIL_WIFE_NAME)" ;;
  SCOUT) local_part="scout" ;;
esac
from="$local_part@$domain"
[[ "$from" =~ ^[a-z0-9._-]+@[a-z0-9.-]+$ ]] || die "mail.env has no valid MAIL_DOMAIN or mailbox name for the role $role."

json_string() {
  # Print $1 as a JSON string with quotes.
  local s="$1"
  s="${s//\\/\\\\}"
  s="${s//\"/\\\"}"
  s="${s//$'\t'/\\t}"
  printf '"%s"' "$s"
}

jmap() {
  # POST the JMAP request on stdin from the app address. Print the response body.
  local out
  if ! out="$(docker run --rm -i --network "$NET_APP" --ip "$APP_IP" -e KEY --entrypoint curl "$STALWART_IMAGE" \
    -sS --max-time 30 --variable %KEY --expand-header 'Authorization: Bearer {{KEY}}' \
    -H 'Content-Type: application/json' --data-binary @- "http://$MAIL_APP_IP:8080/jmap/" 2>&1)"; then
    if grep -qi 'address already in use' <<<"$out"; then
      die "The app container uses the app address. Stop it first: dc.sh stop app"
    fi
    die "The JMAP request failed: $(head -c 300 <<<"$out")"
  fi
  printf '%s' "$out"
}

field_of() {
  # Print the value of the string field $1 in the first JSON object on stdin that contains the text $2.
  grep -o '{[^{}]*'"$2"'[^{}]*}' | head -1 | sed -n 's/.*"'"$1"'":"\([^"]*\)".*/\1/p'
}

USING='"using":["urn:ietf:params:jmap:core","urn:ietf:params:jmap:mail","urn:ietf:params:jmap:submission"]'

# 1. Read the identities and the Drafts and Sent folders.
# The owner account also has identities for its aliases (abuse@, dmarc@, postmaster@).
# Use only the identity of the account address.
resp="$(jmap <<<"{$USING,\"methodCalls\":[[\"Identity/get\",{\"accountId\":\"$ACC\"},\"0\"],[\"Mailbox/get\",{\"accountId\":\"$ACC\",\"properties\":[\"role\"]},\"1\"]]}")"
identity="$(grep -o '"Identity/get",{[^]]*' <<<"$resp" | field_of id "\"email\":\"$from\"" || true)"
drafts="$(field_of id '"role":"drafts"' <<<"$resp" || true)"
sent="$(field_of id '"role":"sent"' <<<"$resp" || true)"
[[ -n "$drafts" && -n "$sent" ]] || die "The account has no Drafts or no Sent folder: $(head -c 300 <<<"$resp")"
if [[ -z "$identity" ]]; then
  die "The account has no sending identity for $from. Stalwart makes one from the account address. Read: $(head -c 300 <<<"$resp")"
fi

# 2. Make the draft and submit it. On success, the message moves from Drafts to Sent.
body="This is a test message from the Scout mail server (work package M4). You can delete it."
email="{\"mailboxIds\":{\"$drafts\":true},\"keywords\":{\"\$draft\":true,\"\$seen\":true},\"from\":[{\"email\":$(json_string "$from")}],\"to\":[{\"email\":$(json_string "$to")}],\"subject\":$(json_string "$subject"),\"bodyValues\":{\"b\":{\"value\":$(json_string "$body")}},\"textBody\":[{\"partId\":\"b\",\"type\":\"text/plain\"}]}"
update="{\"#s1\":{\"mailboxIds/$drafts\":null,\"mailboxIds/$sent\":true,\"keywords/\$draft\":null}}"
req="{$USING,\"methodCalls\":[[\"Email/set\",{\"accountId\":\"$ACC\",\"create\":{\"d1\":$email}},\"0\"],[\"EmailSubmission/set\",{\"accountId\":\"$ACC\",\"create\":{\"s1\":{\"identityId\":\"$identity\",\"emailId\":\"#d1\"}},\"onSuccessUpdateEmail\":$update},\"1\"]]}"
resp="$(jmap <<<"$req")"
email_id="$(grep -o '"created":{"d1":{[^}]*}' <<<"$resp" | sed -n 's/.*"id":"\([^"]*\)".*/\1/p' || true)"
sub_id="$(grep -o '"created":{"s1":{[^}]*}' <<<"$resp" | sed -n 's/.*"id":"\([^"]*\)".*/\1/p' || true)"
[[ -n "$email_id" && -n "$sub_id" ]] || die "Stalwart did not accept the message: $(head -c 400 <<<"$resp")"
log "Stalwart accepted the message. It goes to the relay now."
printf 'sent subject=%s email=%s submission=%s\n' "$subject" "$email_id" "$sub_id"
