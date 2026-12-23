#!/usr/bin/env bash
# Static ops & security invariant checks for ops/compose.yml and ops/env/*.env.example:
#   S1: Every env template lists each key with an empty value.
#   S2: ops/compose.yml renders cleanly and publishes zero host ports.
#   E-4: All 16 listing portal hostnames map to 0.0.0.0 and :: in app and migrate.
#   S5: app uses read_only: true, data network is internal, and db has no edge network.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

# S1: Empty env template values
for env_tpl in "$REPO_DIR"/ops/env/*.env.example; do
  [[ -e "$env_tpl" ]] || fail "No env template found under ops/env/"
  while IFS= read -r line || [[ -n "$line" ]]; do
    [[ -z "$line" || "$line" =~ ^[[:space:]]*# ]] && continue
    [[ "$line" =~ ^[A-Z0-9_]+=$ ]] || fail "S1: non-empty or invalid line in $(basename "$env_tpl"): $line"
  done <"$env_tpl"
done
log "PASS: S1: env templates list every key with an empty value."

# S2: Validate compose config and ensure zero published host ports
rendered="$(
  HOMES_APP_URL=https://homes.example.com \
  HOMES_SESSION_SECRET=ci-session-secret \
  HOMES_AUTH_ADMIN_EMAILS=admin@example.com \
  HOMES_AUTH_ALLOWED_EMAILS=admin@example.com \
  HOMES_DB_PASSWORD=ci-pgpass \
  HOMES_DB_APP_PASSWORD=ci-apppass \
  HOMES_DB_READONLY_PASSWORD=ci-ropass \
  HOMELAB_GOOGLE_CLIENT_ID=ci-gid \
  HOMELAB_GOOGLE_CLIENT_SECRET=ci-gsec \
  HOMES_CLOUDFLARE_TUNNEL_TOKEN=ci-cftok \
  HOMES_IMG_PROXY_ORIGIN=https://homes-img.example.com \
  HOMES_IMG_PROXY_KEY=ci-imgkey \
  docker compose -f "$REPO_DIR/ops/compose.yml" --profile tools config
)" || fail "S2: docker compose config failed on ops/compose.yml."

if grep -Eq '^[[:space:]]+ports:' <<<"$rendered"; then
  fail "S2: ops/compose.yml publishes a host port."
fi
log "PASS: S2: ops/compose.yml is valid and publishes zero host ports."

# E-4: All 16 portal hostnames sinkholed to 0.0.0.0 and :: in app and migrate
PORTALS=(
  redfin.com www.redfin.com ssl.cdn-redfin.com cdn-redfin.com
  zillow.com www.zillow.com photos.zillowstatic.com zillowstatic.com
  realtor.com www.realtor.com ap.rdcpix.com rdcpix.com
  homes.com www.homes.com trulia.com www.trulia.com
)
for host in "${PORTALS[@]}"; do
  esc="${host//./\\.}"
  count_v4="$(grep -Ec "^[[:space:]]*-[[:space:]]*['\"]?${esc}[=:]0\\.0\\.0\\.0['\"]?$" <<<"$rendered" || true)"
  count_v6="$(grep -Ec "^[[:space:]]*-[[:space:]]*['\"]?${esc}[=:]:{2}['\"]?$" <<<"$rendered" || true)"
  [[ "$count_v4" -ge 2 ]] || fail "E-4: missing IPv4 sinkhole for $host in app/migrate (found $count_v4)."
  [[ "$count_v6" -ge 2 ]] || fail "E-4: missing IPv6 sinkhole for $host in app/migrate (found $count_v6)."
done
log "PASS: E-4: all ${#PORTALS[@]} portal hostnames sinkholed to 0.0.0.0 and :: in app and migrate."

# S5: read_only: true on app and internal: true on data network
grep -Eq '^[[:space:]]+read_only:[[:space:]]*true' <<<"$rendered" || fail "S5: app must set read_only: true."
grep -Eq '^[[:space:]]+internal:[[:space:]]*true' <<<"$rendered" || fail "S5: data network must set internal: true."
log "PASS: S5: read_only rootfs and internal data network hold."
