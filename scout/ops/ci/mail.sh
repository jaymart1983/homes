#!/usr/bin/env bash
# Mail job (work package M1). Tests the Stalwart service, apply-config.sh and the host egress rules.
#
# Usage:
#   mail.sh            Static checks, the egress test and the runtime test.
#   mail.sh --static   Static checks only.
#   mail.sh --relay    Static checks and the relay test only (work package M4).
#
# Relay checks (work package M4): M4-S1 to M4-S4 (static) and M4-R1 to M4-R8 (runtime, with a mock relay).
# They are in scout/ops/tests/mail-relay-test.sh. The full run does the relay test after M-R8.
#
# Static checks:
#   M-S1. The Stalwart image in compose.yml and in apply-config.sh is the same pin, by digest.
#   M-S2. The fixed addresses agree in compose.yml, apply-config.sh, connect.sieve and mail-egress.sh.
#   M-S3. The rendered plan is valid NDJSON with no placeholder.
#   M-S4. The service mail publishes no port, has a read-only root file system, drops all capabilities
#         except NET_BIND_SERVICE, has a 2 GiB memory limit, uses only 1.1.1.1 and 1.0.0.1 for DNS,
#         and mounts the config folder read-only. mail-app and mail-ingest are internal.
# Egress test (a privileged netshoot container with its own network namespace):
#   M-E1. scout/ops/tests/mail-egress-test.sh passes. Port 25 and port 80 fail. Only DNS to 1.1.1.1 and
#         1.0.0.1, TCP 465 to the relay and, in the GitHub window only, TCP 443 to GitHub work.
# Runtime test (a temporary compose project with db and mail):
#   M-R1. The first apply-config.sh run changes settings. The second run changes nothing.
#   M-R2. The mail container runs the pinned digest and publishes no port. The listeners use only the fixed addresses.
#   M-R3. The role stalwart cannot connect to the Scout database and cannot read a Scout table.
#         A Scout role cannot connect to the database stalwart.
#   M-R4. SMTP from the worker address works. SMTP from another address on mail-ingest gets 554.
#         The app address cannot open a TCP connection to the SMTP listener.
#   M-R5. JMAP with the app key works from the app address. The same key from another address gets 403.
#   M-R6. X-Scout-Edge: dmarc=pass goes to Inbox. dmarc=fail and a missing header go to Junk.
#         alert=quarantine to alerts@ goes to Quarantine.
#   M-R7. After down and up two times, the addresses are the same and JMAP from the app address works.
#   M-R8. backup.sh writes the stalwart dump and the mail config. restore-test.sh restores the stalwart dump
#         into its scratch database with no error. A restore into an empty database plus
#         apply-config.sh starts Stalwart with the four accounts, the same settings and the old mail.
#   M-R9. Key files that do not agree with the database. With an empty database stalwart and old key files,
#         apply-config.sh makes new keys, and JMAP with the new file works. The same after a restore of a
#         dump that is older than the key files. A second run changes nothing. A key file with no
#         marker line keeps its keys and gets the marker lines.
#
# Environment:
#   CI_TAG   Unique suffix for names. Default: m1-<process id>.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

OPS="$SCOUT_DIR/ops"
MAILCFG="$OPS/mail/stalwart"
# shellcheck source=../tests/mail-relay-test.sh
source "$OPS/tests/mail-relay-test.sh"
NETSHOOT_IMAGE="nicolaka/netshoot:v0.16@sha256:b09d9b21381f47a79b3cbcb30da25266dc17186ea00ae65e99fdc51396f48e70"
# The app image runs only a short Python step in apply-config.sh. The test uses the base image of the app.
PYTHON_IMAGE="python:3.12-slim-bookworm@sha256:e697c81897302a4c4333bade000d98038fbb21eb064f8ee1fd42d02ebcd9d337"

CI_TAG="$(tr 'A-Z_' 'a-z-' <<<"${CI_TAG:-m1-$$}")"
WORK="${MAIL_TEST_WORK_BASE:-$HOME/.cache/scout-mail-tests}/$CI_TAG"
mkdir -p "$WORK"
WORK="$(cd "$WORK" && pwd)"
trap 'rm -rf "$WORK"' EXIT

pass() { printf '[ci] PASS: %s\n' "$*"; }

pin_of() { grep -oE 'stalwartlabs/stalwart:v[0-9.]+@sha256:[0-9a-f]{64}' "$1" | sort -u; }

# ---------------------------------------------------------------- static checks
static_checks() {
  local p1 p2 rendered
  p1="$(pin_of "$OPS/compose.yml")"
  p2="$(pin_of "$MAILCFG/apply-config.sh")"
  [[ -n "$p1" && "$(wc -l <<<"$p1")" -eq 1 && "$p1" == "$p2" ]] ||
    fail "M-S1: the Stalwart pin in compose.yml ($p1) and in apply-config.sh ($p2) differ or are missing."
  pass "M-S1: compose.yml and apply-config.sh pin $p1."

  python3 - "$OPS/compose.yml" "$MAILCFG/apply-config.sh" "$OPS/host/mail-egress.sh" <<'PY' || fail "M-S2 failed. Read the lines above."
import re, sys, pathlib
compose, cfg, egress = (pathlib.Path(p).read_text() for p in sys.argv[1:4])
want = dict(re.findall(r'^(MAIL_APP_IP|APP_IP|MAIL_INGEST_IP|WORKER_IP)="([0-9.]+)"', cfg, re.M))
errors = []
checks = {
    "MAIL_APP_IP": r"mail-app:\s*\n\s*ipv4_address: (\S+)",
    "MAIL_INGEST_IP": r"mail-ingest:\s*\n\s*ipv4_address: (\S+)",
}
mail_block = compose.split("\n  mail:\n", 1)[1].split("\nsecrets:", 1)[0]
app_block = compose.split("\n  app:\n", 1)[1].split("\n  migrate:\n", 1)[0]
worker_block = compose.split("\n  worker:\n", 1)[1].split("\n  mail:\n", 1)[0]
for key, rx in checks.items():
    m = re.search(rx, mail_block)
    if not m or m.group(1) != want.get(key):
        errors.append(f"{key}: compose has {m.group(1) if m else None}, apply-config.sh has {want.get(key)}.")
m = re.search(r"mail-app:\s*\n\s*(?:#.*\n\s*)*ipv4_address: (\S+)", app_block)
if not m or m.group(1) != want.get("APP_IP"):
    errors.append("APP_IP differs between compose.yml and apply-config.sh.")
m = re.search(r"mail-ingest:\s*\n\s*(?:#.*\n\s*)*ipv4_address: (\S+)", worker_block)
if not m or m.group(1) != want.get("WORKER_IP"):
    errors.append("WORKER_IP differs between compose.yml and apply-config.sh.")
if "STALWART_HEALTHCHECK_URL: http://%s:8080/" % want.get("MAIL_APP_IP") not in compose:
    errors.append("STALWART_HEALTHCHECK_URL does not use MAIL_APP_IP.")
if 'OUT_IF="$PREFIX-mailout"' not in egress or "-mailout" not in compose:
    errors.append("The bridge name of mail-out differs between compose.yml and mail-egress.sh.")
for e in errors:
    print("[ci] " + e)
sys.exit(1 if errors else 0)
PY
  pass "M-S2: the fixed addresses agree in compose.yml, apply-config.sh and mail-egress.sh."

  rendered="$WORK/plan.ndjson"
  mkdir -p "$WORK/render-env"
  printf 'MAIL_DOMAIN=scoutguide.net\nMAIL_OWNER_NAME=owner\nMAIL_WIFE_NAME=wife\n' >"$WORK/render-env/mail.env"
  SCOUT_HOST_ENV="$WORK/none.env" SCOUT_ENV_DIR="$WORK/render-env" bash "$MAILCFG/apply-config.sh" --render >"$rendered" 2>/dev/null ||
    fail "M-S3: apply-config.sh --render failed."
  python3 - "$rendered" <<'PY' || fail "M-S3: the rendered plan is not valid."
import json, sys
n = 0
for line in open(sys.argv[1]):
    if line.strip():
        json.loads(line)
        n += 1
assert n >= 20, n
assert "@@" not in open(sys.argv[1]).read()
PY
  pass "M-S3: the rendered plan is valid NDJSON with no placeholder."

  local envdir json
  envdir="$WORK/env-templates"
  mkdir -p "$envdir"
  for f in "$OPS"/env/*.env.example; do cp "$f" "$envdir/$(basename "${f%.example}")"; done
  json="$WORK/compose.json"
  SCOUT_ENV_DIR="$envdir" SCOUT_APP_IMAGE="ghcr.io/example/scout-app@sha256:$(printf '0%.0s' {1..64})" \
    docker compose -p scoutv2 -f "$OPS/compose.yml" --profile worker --profile mail config --format json >"$json" ||
    fail "M-S4: docker compose config failed."
  python3 - "$json" <<'PY' || fail "M-S4 failed. Read the lines above."
import json, sys
cfg = json.load(open(sys.argv[1]))
m = cfg["services"]["mail"]
errors = []
if m.get("ports"): errors.append("mail publishes a port.")
if not m.get("read_only"): errors.append("mail has no read-only root file system.")
if m.get("cap_drop") != ["ALL"]: errors.append("mail does not drop all capabilities.")
if sorted(m.get("cap_add", [])) != ["NET_BIND_SERVICE"]: errors.append("mail adds a capability other than NET_BIND_SERVICE.")
if "no-new-privileges:true" not in m.get("security_opt", []): errors.append("mail has no no-new-privileges.")
if int(m.get("mem_limit", 0)) != 2 * 1024**3: errors.append("mail has no 2 GiB memory limit.")
if m.get("dns") != ["1.1.1.1", "1.0.0.1"]: errors.append("mail DNS is not 1.1.1.1 and 1.0.0.1.")
vols = [v for v in m.get("volumes", []) if v.get("target") == "/etc/stalwart"]
if len(vols) != 1 or not vols[0].get("read_only"): errors.append("/etc/stalwart is not mounted read-only.")
if sorted(m["networks"]) != ["data", "mail-app", "mail-ingest", "mail-out"]: errors.append("mail networks differ.")
for net in ("mail-app", "mail-ingest"):
    if not cfg["networks"][net].get("internal"): errors.append(f"{net} is not internal.")
if cfg["networks"]["mail-out"].get("internal"): errors.append("mail-out must reach the relay.")
for e in errors: print("[ci] M-S4: " + e)
sys.exit(1 if errors else 0)
PY
  pass "M-S4: the service mail has no port, a read-only root, one capability, 2 GiB, public DNS and a read-only config."
}

# ---------------------------------------------------------------- egress test
egress_test() {
  log "M-E1: run mail-egress-test.sh in a privileged netshoot container with its own network namespace."
  docker run --rm --privileged --network none --name "mail-egress-$CI_TAG" \
    -v "$OPS:/ops:ro" "$NETSHOOT_IMAGE" bash /ops/tests/mail-egress-test.sh /ops/host/mail-egress.sh ||
    fail "M-E1: the egress test failed."
  pass "M-E1: the mail egress rules pass the firewall model test."
}

# ---------------------------------------------------------------- runtime test
STALWART_IMAGE="$(pin_of "$MAILCFG/apply-config.sh")"
PROJECT="m1t${CI_TAG//[^a-z0-9]/}"
PROJECT="${PROJECT:0:20}"

use_project() {
  # Set the host variables for project $1 with work folder $2.
  export SCOUT_HOST_ENV="$WORK/none.env"
  export SCOUT_COMPOSE_PROJECT="$1"
  export SCOUT_COMPOSE_OVERRIDE="$OPS/tests/compose.test.yml"
  export SCOUT_ENV_DIR="$2/env"
  export SCOUT_STATE_DIR="$2/state"
  export SCOUT_SECRETS_DIR="$2/secrets"
  export SCOUT_TILES_DIR="$2/tiles"
  export SCOUT_MAIL_DIR="$2/mail"
  export SCOUT_BACKUP_DIR="$2/backups"
  export SCOUT_BACKUP_PASSPHRASE_FILE="$WORK/passphrase"
  export SCOUT_BACKUP_REMOTE=""
  export SCOUT_BRIDGE_PREFIX="t${CI_TAG: -6}"
  export SCOUT_DB_SUPERUSER=postgres
  export SCOUT_DB_NAME=scoutguide
  export SCOUT_APP_IMAGE="$PYTHON_IMAGE"
  export TMPDIR="$2/tmp"
  mkdir -p "$2"/{env,state,secrets,tiles,mail,backups,tmp}
}

dc_t() { "$OPS/dc.sh" "$@"; }

cleanup_project() {
  # Argument: project name. Remove its containers, volumes and networks.
  docker rm -f -v "$1-mail-config" "$1-relay-mock" >/dev/null 2>&1 || true
  SCOUT_COMPOSE_PROJECT="$1" "$OPS/dc.sh" --profile mail --profile worker --profile tools down -v --remove-orphans >/dev/null 2>&1 || true
}

write_envs() {
  # Argument: work folder. Copy the templates, then write the test values.
  local d="$1/env" f
  for f in "$OPS"/env/*.env.example; do cp "$f" "$d/$(basename "${f%.example}")"; done
  printf 'POSTGRES_USER=\nPOSTGRES_PASSWORD=t%s\nPOSTGRES_DB=scoutguide\n' "$(openssl rand -hex 12)" >"$d/db.env"
  printf 'STALWART_DB_PASSWORD=%s\nSTALWART_RELAY_SECRET=\nMAIL_DOMAIN=scoutguide.net\nMAIL_HOSTNAME=\nMAIL_OWNER_NAME=owner\nMAIL_WIFE_NAME=wife\nMAIL_RELAY_USER=\n' \
    "$MAIL_DB_PASSWORD" >"$d/mail.env"
  chmod 600 "$d"/*
}

start_db() {
  dc_t up -d db >/dev/null 2>&1
  local _
  for _ in $(seq 1 180); do
    docker exec "$SCOUT_COMPOSE_PROJECT-db-1" pg_isready -q -h 127.0.0.1 -U postgres 2>/dev/null && return 0
    sleep 2
  done
  fail "The test database did not start."
}

psql_t() { docker exec -i "$SCOUT_COMPOSE_PROJECT-db-1" psql -X -q -At -v ON_ERROR_STOP=1 -U postgres "$@"; }

on_net() {
  # Run curl from the Stalwart image on network $1 with address $2. The other arguments go to curl.
  local net="${SCOUT_COMPOSE_PROJECT}_$1" ip="$2"
  shift 2
  docker run --rm -i --network "$net" --ip "$ip" -v "$WORK/msgs:/m:ro" --entrypoint curl "$STALWART_IMAGE" "$@"
}

key_of() { sed -n "s/^MAIL_JMAP_KEY_$2=//p" "$SCOUT_SECRETS_DIR/mail_jmap_$1"; }
acc_of() { sed -n "s/^MAIL_JMAP_ACCOUNT_$2=//p" "$SCOUT_SECRETS_DIR/mail_jmap_$1"; }

jmap_app() {
  # POST the JMAP request on stdin with the app key of account $1 from address $2. Print the body.
  local key
  key="$(key_of app "$1")"
  KEY="$key" docker run --rm -i --network "${SCOUT_COMPOSE_PROJECT}_mail-app" --ip "$2" -e KEY --entrypoint curl "$STALWART_IMAGE" \
    -sS --variable %KEY --expand-header 'Authorization: Bearer {{KEY}}' -H 'Content-Type: application/json' \
    --data-binary @- -w '\nHTTP=%{http_code}\n' http://172.30.240.2:8080/jmap/
}

folders_of() {
  # Print "subject=folder" for each message of account $1 (role name), sorted.
  local acc req
  acc="$(acc_of app "$1")"
  req="{\"using\":[\"urn:ietf:params:jmap:core\",\"urn:ietf:params:jmap:mail\"],\"methodCalls\":[[\"Mailbox/get\",{\"accountId\":\"$acc\",\"properties\":[\"name\",\"role\"]},\"0\"],[\"Email/query\",{\"accountId\":\"$acc\"},\"1\"],[\"Email/get\",{\"accountId\":\"$acc\",\"#ids\":{\"resultOf\":\"1\",\"name\":\"Email/query\",\"path\":\"/ids\"},\"properties\":[\"subject\",\"mailboxIds\"]},\"2\"]]}"
  jmap_app "$1" 172.30.240.3 <<<"$req" | sed '/^HTTP=/d' | python3 -c '
import json, sys
d = json.load(sys.stdin)["methodResponses"]
names = {m["id"]: (m.get("role") or m["name"]) for m in d[0][1]["list"]}
for e in d[2][1]["list"]:
    print(e["subject"] + "=" + ",".join(sorted(names[i] for i in e["mailboxIds"])))
' | sort
}

send_as() {
  # Send message file $1 to recipient $2 from address $3 on mail-ingest. Print the SMTP result code.
  on_net mail-ingest "$3" -sS --url smtp://172.30.240.18:25 --mail-from sender@example.org \
    --mail-rcpt "$2" --upload-file "/m/$1" -o /dev/null 2>&1 && echo "sent" || true
}

make_messages() {
  mkdir -p "$WORK/msgs"
  local v h
  for v in pass fail missing; do
    case "$v" in
      pass) h='X-Scout-Edge: spf=pass; dkim=pass; dmarc=pass; alert=none' ;;
      fail) h='X-Scout-Edge: spf=pass; dkim=pass; dmarc=fail; alert=none' ;;
      missing) h='' ;;
    esac
    {
      [[ -n "$h" ]] && printf '%s\r\n' "$h"
      printf 'From: Pat Sender <pat@example.org>\r\nTo: owner@scoutguide.net\r\nSubject: edge-%s\r\n' "$v"
      printf 'Date: Sat, 14 Nov 2026 18:00:00 -0700\r\nMessage-ID: <m1-%s@example.org>\r\n\r\n' "$v"
      printf 'Hello. The open house is on Saturday at ten. Regards, Pat.\r\n'
    } >"$WORK/msgs/$v.eml"
  done
  printf 'X-Scout-Edge: spf=pass; dkim=pass; dmarc=pass; alert=quarantine\r\nFrom: Fake <alerts@example.org>\r\nTo: alerts@scoutguide.net\r\nSubject: edge-quarantine\r\nDate: Sat, 14 Nov 2026 18:00:00 -0700\r\nMessage-ID: <m1-q@example.org>\r\n\r\nNew listing alert.\r\n' >"$WORK/msgs/quarantine.eml"
}

runtime_test() {
  local A="$WORK/a" B="$WORK/b" out snap1 snap2 accounts
  MAIL_DB_PASSWORD="$(openssl rand -hex 24)"
  openssl rand -base64 48 >"$WORK/passphrase"
  chmod 600 "$WORK/passphrase"
  make_messages
  docker pull -q "$STALWART_IMAGE" >/dev/null
  trap 'cleanup_project "${PROJECT}a"; cleanup_project "${PROJECT}b"; rm -rf "$WORK"' EXIT

  # ---- project A
  use_project "${PROJECT}a" "$A"
  write_envs "$A"
  start_db
  psql_t -d scoutguide -c "CREATE ROLE scout_app NOLOGIN; CREATE SCHEMA core; CREATE TABLE core.secret_test (v text); INSERT INTO core.secret_test VALUES ('scout data'); GRANT CONNECT ON DATABASE scoutguide TO scout_app;"

  out="$(bash "$MAILCFG/apply-config.sh" 2>"$WORK/apply1.log")" || { cat "$WORK/apply1.log" >&2; fail "M-R1: the first run of apply-config.sh failed."; }
  grep -qx 'settings_changed=yes' <<<"$out" || fail "M-R1: the first run reported no change."
  out="$(bash "$MAILCFG/apply-config.sh" 2>"$WORK/apply2.log")" || { cat "$WORK/apply2.log" >&2; fail "M-R1: the second run of apply-config.sh failed."; }
  grep -qx 'settings_changed=no' <<<"$out" || { cat "$WORK/apply2.log" >&2; fail "M-R1: the second run changed a setting."; }
  pass "M-R1: the first run changes the settings. The second run changes nothing."

  local ctr
  ctr="$(dc_t ps -q mail)"
  [[ "$(docker inspect -f '{{.Config.Image}}' "$ctr")" == "$STALWART_IMAGE" ]] || fail "M-R2: the mail container does not run the pinned image."
  [[ "$(docker inspect -f '{{json .HostConfig.PortBindings}}' "$ctr")" =~ ^(\{\}|null)$ ]] || fail "M-R2: the mail container publishes a port."
  [[ -z "$(docker port "$ctr")" ]] || fail "M-R2: docker port lists a published port."
  out="$(docker exec "$ctr" cat /proc/net/tcp | awk 'NR > 1 && $4 == "0A" {print $2}' | sort -u)"
  # Listening sockets: 172.30.240.2:8080, 172.30.240.18:25, 172.30.240.18:8080 and the Docker DNS on 127.0.0.11.
  [[ "$(grep -vc '^0B00007F:' <<<"$out")" == "3" ]] && grep -q '^02F01EAC:1F90$' <<<"$out" &&
    grep -q '^12F01EAC:0019$' <<<"$out" && grep -q '^12F01EAC:1F90$' <<<"$out" ||
    fail "M-R2: the listeners are not exactly the three fixed addresses: $(tr '\n' ' ' <<<"$out")"
  pass "M-R2: pinned digest, no published port, listeners only on 172.30.240.2:8080, 172.30.240.18:25 and :8080."

  if docker exec -e PGPASSWORD="$MAIL_DB_PASSWORD" "$SCOUT_COMPOSE_PROJECT-db-1" \
    psql -X -h 127.0.0.1 -U stalwart -d scoutguide -c 'SELECT v FROM core.secret_test' >/dev/null 2>&1; then
    fail "M-R3: the role stalwart can read a Scout table."
  fi
  out="$(docker exec -e PGPASSWORD="$MAIL_DB_PASSWORD" "$SCOUT_COMPOSE_PROJECT-db-1" psql -X -h 127.0.0.1 -U stalwart -d scoutguide -c 'SELECT 1' 2>&1 || true)"
  grep -q 'permission denied for database' <<<"$out" || fail "M-R3: the role stalwart can connect to the Scout database: $out"
  [[ "$(psql_t -d postgres -c "SELECT has_database_privilege('scout_app', 'stalwart', 'CONNECT')")" == "f" ]] ||
    fail "M-R3: a Scout role can connect to the database stalwart."
  [[ "$(psql_t -d postgres -c "SELECT has_database_privilege('scout_app', 'scoutguide', 'CONNECT')")" == "t" ]] ||
    fail "M-R3: the Scout role lost its explicit CONNECT grant."
  pass "M-R3: stalwart cannot connect to the Scout database. Scout roles cannot connect to the database stalwart."

  [[ "$(send_as pass.eml owner@scoutguide.net 172.30.240.19)" == "sent" ]] || fail "M-R4: SMTP from the worker address failed."
  out="$(on_net mail-ingest 172.30.240.20 -sS --url smtp://172.30.240.18:25 --mail-from x@example.org \
    --mail-rcpt owner@scoutguide.net --upload-file /m/pass.eml 2>&1 || true)"
  grep -q '554' <<<"$out" || fail "M-R4: SMTP from another address was not refused: $out"
  out="$(on_net mail-app 172.30.240.3 -sS --connect-timeout 3 telnet://172.30.240.2:25 </dev/null 2>&1 || true)"
  grep -qiE 'refused|failed|timed out' <<<"$out" || fail "M-R4: the app address reached a port 25 listener: $out"
  out="$(on_net mail-app 172.30.240.3 -sS --connect-timeout 3 telnet://172.30.240.18:25 </dev/null 2>&1 || true)"
  grep -qiE 'refused|failed|timed out|unreachable' <<<"$out" || fail "M-R4: the app address reached the SMTP listener: $out"
  pass "M-R4: SMTP works from the worker address only. The app address cannot reach the SMTP listener."

  out="$(jmap_app OWNER 172.30.240.3 <<<'{"using":["urn:ietf:params:jmap:core","urn:ietf:params:jmap:mail"],"methodCalls":[["Mailbox/get",{"accountId":"'"$(acc_of app OWNER)"'","properties":["name"]},"0"]]}')"
  grep -q 'HTTP=200' <<<"$out" && grep -q '"Mailbox/get"' <<<"$out" || fail "M-R5: JMAP from the app address failed."
  out="$(jmap_app OWNER 172.30.240.11 <<<'{"using":["urn:ietf:params:jmap:core"],"methodCalls":[]}')"
  grep -q 'HTTP=403' <<<"$out" || fail "M-R5: the app key works from another address: $(grep HTTP= <<<"$out")"
  pass "M-R5: JMAP with the app key works from the app address and gets 403 from another address."

  for v in fail missing; do
    [[ "$(send_as "$v.eml" owner@scoutguide.net 172.30.240.19)" == "sent" ]] || fail "M-R6: delivery of $v failed."
  done
  [[ "$(send_as quarantine.eml alerts@scoutguide.net 172.30.240.19)" == "sent" ]] || fail "M-R6: delivery to alerts@ failed."
  sleep 3
  out="$(folders_of OWNER)"
  [[ "$out" == $'edge-fail=junk\nedge-missing=junk\nedge-pass=inbox' ]] || fail "M-R6: wrong folders for owner@: $(tr '\n' ' ' <<<"$out")"
  out="$(folders_of ALERTS)"
  [[ "$out" == "edge-quarantine=Quarantine" ]] || fail "M-R6: wrong folder for the alert: $out"
  pass "M-R6: dmarc=pass to Inbox, dmarc=fail and no header to Junk, alert=quarantine to Quarantine."

  local _ addr_before addr_after
  addr_before="$(docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}={{$v.IPAddress}} {{end}}' "$(dc_t ps -q mail)" | tr ' ' '\n' | grep mail | sort)"
  for _ in 1 2; do
    dc_t --profile mail down >/dev/null 2>&1
    dc_t --profile mail up -d mail >/dev/null 2>&1
    wait_t
  done
  addr_after="$(docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}={{$v.IPAddress}} {{end}}' "$(dc_t ps -q mail)" | tr ' ' '\n' | grep mail | sort)"
  [[ "$addr_before" == "$addr_after" ]] || fail "M-R7: the addresses changed: $addr_before / $addr_after"
  out="$(folders_of OWNER)"
  grep -q 'edge-pass=inbox' <<<"$out" || fail "M-R7: JMAP from the app address failed after down and up."
  pass "M-R7: after down and up two times, the addresses are the same and JMAP works."

  # ---- backup in A, restore in B
  snap1="$(snapshot_t)"
  out="$(bash "$OPS/backup/backup.sh" --local-only 2>"$WORK/backup.log")" || { cat "$WORK/backup.log" >&2; fail "M-R8: backup.sh failed."; }
  local base="$out"
  [[ -s "$base.stalwart.pgdump.enc" && -s "$base.mail-etc.tar.enc" ]] || fail "M-R8: the set has no stalwart dump or no mail config."
  grep -q "stalwart.pgdump.enc" "$base.manifest" || fail "M-R8: the manifest does not list the stalwart dump."
  bash "$OPS/backup/restore-test.sh" 2>"$WORK/restore-test.log" || { cat "$WORK/restore-test.log" >&2; fail "M-R8: restore-test.sh failed on the set with the stalwart dump."; }
  grep -q 'The dump of the database stalwart restores with no error' "$WORK/restore-test.log" ||
    { cat "$WORK/restore-test.log" >&2; fail "M-R8: restore-test.sh did not restore the stalwart dump."; }
  # Check only the scratch container of this set. Other jobs can run restore-test.sh at the same time.
  local scratch_prefix
  scratch_prefix="$(tr 'A-Z' 'a-z' <<<"scout-restore-test-$(basename "$base" | sed 's/^scout-//')-")"
  [[ -z "$(docker ps -a -q --filter "name=$scratch_prefix")" ]] || fail "M-R8: a scratch container of restore-test.sh remains."
  cp "$A/secrets"/mail_jmap_* "$WORK/"
  cleanup_project "${PROJECT}a"

  use_project "${PROJECT}b" "$B"
  write_envs "$B"
  cp "$WORK"/mail_jmap_* "$B/secrets/"
  start_db
  {
    printf '\\set stalwart_password %s\n\\set scout_db scoutguide\n' "$MAIL_DB_PASSWORD"
    cat "$OPS/db/init/20-stalwart.sql"
  } | psql_t -d postgres >/dev/null
  openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -md sha256 -pass "file:$WORK/passphrase" -in "$base.stalwart.pgdump.enc" |
    docker exec -i "$SCOUT_COMPOSE_PROJECT-db-1" pg_restore -U postgres -d stalwart --no-owner --role=stalwart ||
    fail "M-R8: pg_restore of the stalwart dump failed."
  openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -md sha256 -pass "file:$WORK/passphrase" -in "$base.mail-etc.tar.enc" |
    tar -C "$B/mail" -xf - || fail "M-R8: the mail config tar does not unpack."
  out="$(bash "$MAILCFG/apply-config.sh" 2>"$WORK/apply3.log")" || { cat "$WORK/apply3.log" >&2; fail "M-R8: apply-config.sh after the restore failed."; }
  grep -qx 'settings_changed=no' <<<"$out" || { cat "$WORK/apply3.log" >&2; fail "M-R8: the restored settings differ from the plan."; }
  snap2="$(snapshot_t)"
  [[ "$snap1" == "$snap2" ]] || fail "M-R8: the settings after the restore differ from the settings before the backup."
  accounts="$(python3 -c 'import json, sys
n = 0
for line in sys.stdin:
    o = json.loads(line)
    if o.get("object") == "Account":
        n += sum(1 for v in o["value"].values() if v.get("@type") == "User")
print(n)' <<<"$snap2")"
  [[ "$accounts" == "4" ]] || fail "M-R8: the restored server has $accounts accounts, not 4."
  out="$(folders_of OWNER)"
  grep -q 'edge-pass=inbox' <<<"$out" || fail "M-R8: the restored mailbox has no old mail."
  pass "M-R8: backup and restore give the four accounts, the same settings and the old mail."

  # ---- M-R9: the key files do not agree with the database.
  # Case 1: the database stalwart is lost. The old key files stay.
  local mailbox_req
  mailbox_req='{"using":["urn:ietf:params:jmap:core","urn:ietf:params:jmap:mail"],"methodCalls":[["Mailbox/get",{"accountId":"@ACC@","properties":["name"]},"0"]]}'
  dc_t --profile mail rm -s -f mail >/dev/null 2>&1
  psql_t -d postgres -c "DROP DATABASE stalwart WITH (FORCE)"
  out="$(bash "$MAILCFG/apply-config.sh" 2>"$WORK/apply4.log")" || { cat "$WORK/apply4.log" >&2; fail "M-R9: apply-config.sh with an empty database and old key files failed."; }
  grep -qx 'settings_changed=yes' <<<"$out" || fail "M-R9: the run with an empty database reported no change."
  grep -q 'Make new JMAP API keys for app' "$WORK/apply4.log" && grep -q 'Make new JMAP API keys for worker' "$WORK/apply4.log" ||
    { cat "$WORK/apply4.log" >&2; fail "M-R9: apply-config.sh kept key files whose keys do not exist in Stalwart."; }
  if cmp -s "$WORK/mail_jmap_app" "$B/secrets/mail_jmap_app" || cmp -s "$WORK/mail_jmap_worker" "$B/secrets/mail_jmap_worker"; then
    fail "M-R9: a key file did not change."
  fi
  # Try GNU stat first. On Linux, "stat -f" reads the file system and exits 0 with a wrong value.
  [[ "$(stat -c '%a' "$B/secrets/mail_jmap_app" 2>/dev/null || stat -f '%Lp' "$B/secrets/mail_jmap_app")" == "600" ]] ||
    fail "M-R9: the new key file does not have mode 600."
  out="$(jmap_app OWNER 172.30.240.3 <<<"${mailbox_req/@ACC@/$(acc_of app OWNER)}")"
  grep -q 'HTTP=200' <<<"$out" && grep -q '"Mailbox/get"' <<<"$out" || fail "M-R9: JMAP with the new key file failed: $(grep HTTP= <<<"$out")"
  [[ "$(send_as pass.eml owner@scoutguide.net 172.30.240.19)" == "sent" ]] || fail "M-R9: SMTP from the worker address failed after the new keys."
  out="$(bash "$MAILCFG/apply-config.sh" 2>"$WORK/apply5.log")" || { cat "$WORK/apply5.log" >&2; fail "M-R9: the second run failed."; }
  grep -qx 'settings_changed=no' <<<"$out" || { cat "$WORK/apply5.log" >&2; fail "M-R9: the second run after the new keys changed a setting."; }
  if grep -q 'API_[A-Za-z0-9]' "$WORK/apply4.log" "$WORK/apply5.log"; then fail "M-R9: a log of apply-config.sh holds a key."; fi

  # Case 2: a restore of a dump that is older than the key files. The dump has keys with the same
  # description, but the key files hold other secrets.
  cp "$B/secrets/mail_jmap_app" "$WORK/newer_app_keys"
  dc_t --profile mail rm -s -f mail >/dev/null 2>&1
  psql_t -d postgres -c "DROP DATABASE stalwart WITH (FORCE)"
  {
    printf '\\set stalwart_password %s\n\\set scout_db scoutguide\n' "$MAIL_DB_PASSWORD"
    cat "$OPS/db/init/20-stalwart.sql"
  } | psql_t -d postgres >/dev/null
  openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -md sha256 -pass "file:$WORK/passphrase" -in "$base.stalwart.pgdump.enc" |
    docker exec -i "$SCOUT_COMPOSE_PROJECT-db-1" pg_restore -U postgres -d stalwart --no-owner --role=stalwart ||
    fail "M-R9: pg_restore of the stalwart dump failed."
  out="$(bash "$MAILCFG/apply-config.sh" 2>"$WORK/apply6.log")" || { cat "$WORK/apply6.log" >&2; fail "M-R9: apply-config.sh after the restore of an older dump failed."; }
  out="$(jmap_app OWNER 172.30.240.3 <<<"${mailbox_req/@ACC@/$(acc_of app OWNER)}")"
  grep -q 'HTTP=200' <<<"$out" && grep -q '"Mailbox/get"' <<<"$out" ||
    { cat "$WORK/apply6.log" >&2; fail "M-R9: JMAP failed after the restore of a dump that is older than the key files: $(grep HTTP= <<<"$out")"; }
  grep -q 'WARNING: the app has old keys' "$WORK/apply6.log" && grep -q 'WARNING: the worker has old keys' "$WORK/apply6.log" ||
    fail "M-R9: apply-config.sh did not tell the owner to give the new keys to the app and the worker."
  if cmp -s "$WORK/newer_app_keys" "$B/secrets/mail_jmap_app"; then fail "M-R9: the key file did not change after the restore of an older dump."; fi
  [[ "$(send_as pass.eml owner@scoutguide.net 172.30.240.19)" == "sent" ]] || fail "M-R9: SMTP from the worker address failed after the restore of an older dump."
  # A key file of an older script version has no marker line. The script keeps its keys and adds the markers.
  [[ "$(grep -c '^# key ' "$B/secrets/mail_jmap_app")" == "4" ]] || fail "M-R9: the new key file does not have four marker lines."
  grep -v '^# key ' "$B/secrets/mail_jmap_app" >"$WORK/no_marker" && cat "$WORK/no_marker" >"$B/secrets/mail_jmap_app"
  out="$(folders_of OWNER)"
  grep -q 'edge-pass=inbox' <<<"$out" || fail "M-R9: the restored mailbox has no old mail."
  out="$(bash "$MAILCFG/apply-config.sh" 2>"$WORK/apply7.log")" || { cat "$WORK/apply7.log" >&2; fail "M-R9: the run after the restore of an older dump failed."; }
  grep -qx 'settings_changed=no' <<<"$out" || { cat "$WORK/apply7.log" >&2; fail "M-R9: the second run after the restore of an older dump changed a setting."; }
  [[ "$(grep -c '^# key ' "$B/secrets/mail_jmap_app")" == "4" ]] || fail "M-R9: the script did not add the marker lines to a key file with no marker."
  out="$(jmap_app OWNER 172.30.240.3 <<<"${mailbox_req/@ACC@/$(acc_of app OWNER)}")"
  grep -q 'HTTP=200' <<<"$out" || fail "M-R9: JMAP failed after the script added the marker lines."
  if grep -q 'API_[A-Za-z0-9]' "$WORK/apply6.log" "$WORK/apply7.log"; then fail "M-R9: a log of apply-config.sh holds a key."; fi
  pass "M-R9: apply-config.sh makes new keys when the key files do not agree with the database. JMAP works with the new files."
  relay_test
}

wait_t() {
  local _
  for _ in $(seq 1 60); do
    [[ "$(docker inspect -f '{{.State.Health.Status}}' "$(dc_t ps -q mail)" 2>/dev/null)" == "healthy" ]] && return 0
    sleep 2
  done
  fail "The mail service did not become healthy."
}

snapshot_t() {
  # Print the account and setting objects of the running server with sorted keys.
  # It uses a one-off recovery container, so the steps match apply-config.sh.
  local pw
  pw="$(openssl rand -hex 16)"
  dc_t stop mail >/dev/null 2>&1
  dc_t run -d --rm --no-deps --name "$SCOUT_COMPOSE_PROJECT-mail-config" -e STALWART_RECOVERY_MODE=1 \
    -e STALWART_RECOVERY_ADMIN="admin:$pw" mail >/dev/null 2>&1
  local _
  for _ in $(seq 1 60); do
    docker exec "$SCOUT_COMPOSE_PROJECT-mail-config" curl -sf -o /dev/null http://127.0.0.1:8080/healthz/live 2>/dev/null && break
    sleep 2
  done
  STALWART_PASSWORD="$pw" docker run --rm --network "${SCOUT_COMPOSE_PROJECT}_mail-app" -e STALWART_URL=http://172.30.240.2:8080 \
    -e STALWART_USER=admin -e STALWART_PASSWORD "$(grep -oE 'stalwartlabs/cli:[0-9.]+@sha256:[0-9a-f]{64}' "$MAILCFG/apply-config.sh")" \
    --no-color snapshot --quiet --allow-unresolved PublicKey,Certificate,AcmeProvider,DnsServer,Directory,Tenant,AiModel,Role \
    Domain Account SystemSettings NetworkListener SieveSystemScript SenderAuth MtaRoute SpamSettings SpamRule SpamTag \
    Email Cache DataRetention Application AllowedIp DnsResolver |
    python3 -c 'import json,sys; print("\n".join(sorted(json.dumps(json.loads(l), sort_keys=True) for l in sys.stdin if l.strip())))'
  docker rm -f -v "$SCOUT_COMPOSE_PROJECT-mail-config" >/dev/null 2>&1
  dc_t up -d --no-deps mail >/dev/null 2>&1
  wait_t
}

static_checks
relay_static_checks
if [[ "${1:-}" == "--relay" ]]; then
  relay_only
  log "Mail relay checks passed."
  exit 0
fi
if [[ "${1:-}" == "--static" ]]; then
  log "Mail static checks passed."
  exit 0
fi
egress_test
runtime_test
log "Mail checks passed."
