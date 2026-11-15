#!/usr/bin/env bash
# Address check of the Email Worker (PLAN.md row M2, subsystem-mail.md section 5.1 item 2).
#
# The Worker accepts mail only for the addresses in addresses.txt. Stalwart accepts mail only for its
# accounts and enabled aliases (scout/ops/mail/stalwart/plan.ndjson.tmpl). This check fails when the
# two lists are different, for example when an alias exists in Stalwart but not in the Worker list.
#
# Steps:
#   A-1. Render the M1 plan with test names. sync-addresses.py check must pass.
#   A-2. Self-test: add an alias to the plan. The check must fail and name the alias.
#   A-3. Self-test: add an address to the Worker list. The check must fail and name the address.
# The script uses test names only. It reads no real mail.env.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

EDGE="$SCOUT_DIR/ops/cloudflare/mail-edge"
SYNC="$EDGE/sync-addresses.py"
command -v python3 >/dev/null || fail "python3 is not installed."

WORK="$(mktemp -d "${TMPDIR:-/tmp}/scout-mail-addresses.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/env"
printf 'MAIL_DOMAIN=scoutguide.net\nMAIL_OWNER_NAME=owner\nMAIL_WIFE_NAME=wife\n' >"$WORK/env/mail.env"

SCOUT_HOST_ENV="$WORK/none.env" SCOUT_ENV_DIR="$WORK/env" \
  bash "$SCOUT_DIR/ops/mail/stalwart/apply-config.sh" --render >"$WORK/plan.ndjson" 2>"$WORK/render.log" ||
  { cat "$WORK/render.log" >&2; fail "A-1: apply-config.sh --render failed."; }

python3 -I "$SYNC" check --env "$WORK/env/mail.env" --directory "$WORK/plan.ndjson" ||
  fail "A-1: the Worker list (addresses.txt) and the Stalwart plan are different. Make them equal."
log "A-1 passed: the Worker list equals the accounts and aliases of the Stalwart plan."

# A-2. Add the alias "sales" to the owner account.
python3 -I - "$WORK/plan.ndjson" "$WORK/plan-extra.ndjson" <<'PY'
import json, sys
out = []
for line in open(sys.argv[1], encoding="utf-8"):
    obj = json.loads(line)
    if obj.get("object") == "Account":
        obj["value"]["acc-owner"]["aliases"]["9"] = {"name": "sales", "domainId": "#dom", "enable": True}
        line = json.dumps(obj) + "\n"
    out.append(line)
open(sys.argv[2], "w", encoding="utf-8").writelines(out)
PY
rc=0
python3 -I "$SYNC" check --env "$WORK/env/mail.env" --directory "$WORK/plan-extra.ndjson" 2>"$WORK/a2.log" || rc=$?
[[ "$rc" == "1" ]] || fail "A-2: the check did not fail (exit $rc) for an alias that is only in Stalwart."
grep -q 'sales@scoutguide.net is in the Stalwart directory but not in the Worker list' "$WORK/a2.log" ||
  fail "A-2: the check did not name the missing alias."
log "A-2 passed: an alias in Stalwart but not in the Worker list fails the check."

# A-3. Add an address to the Worker list only.
{ cat "$EDGE/addresses.txt"; printf 'old@{domain}\n'; } >"$WORK/addresses-extra.txt"
rc=0
python3 -I "$SYNC" check --env "$WORK/env/mail.env" --directory "$WORK/plan.ndjson" \
  --list "$WORK/addresses-extra.txt" 2>"$WORK/a3.log" || rc=$?
[[ "$rc" == "1" ]] || fail "A-3: the check did not fail (exit $rc) for an address that is only in the Worker list."
grep -q 'old@scoutguide.net is in the Worker list but not in the Stalwart directory' "$WORK/a3.log" ||
  fail "A-3: the check did not name the extra address."
log "A-3 passed: an address in the Worker list but not in Stalwart fails the check."
