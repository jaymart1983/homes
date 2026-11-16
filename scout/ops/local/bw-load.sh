#!/usr/bin/env bash
# Load the Scout machine secrets from the Bitwarden folder "AiAutomation" into RAM (HANDOFF.md section 6.1).
#
# Usage:
#   scout/ops/local/bw-load.sh           Log in or unlock, load each item of the folder, then lock the vault.
#   scout/ops/local/bw-load.sh --status  Show the loaded variable names. Never show a value.
#   scout/ops/local/bw-load.sh --clear   Delete the RAM files, stop the keep-alive and lock the vault.
#
# Each item of the folder gives one or more variables:
#   - The variable name is the custom field "env" of the item. Without that field it is the item name in
#     upper case, with "_" for each other character. Example: "Cloudflare API" gives CLOUDFLARE_API.
#   - The value is the login password, the SSH private key or the note, in that order.
#   - Each other text or hidden custom field gives <NAME>_<FIELD>. Example: a field "alias" gives <NAME>_ALIAS.
#   - Each attachment (for example a signing key file) goes to a RAM file. <NAME>_FILE holds its path.
#     More attachments also give <NAME>_FILE_<FILENAME>.
#
# The values go to $XDG_RUNTIME_DIR/scout-secrets.env and the files to $XDG_RUNTIME_DIR/scout-secrets.d
# (tmpfs, mode 600). No secret goes to a disk. They stay until WSL stops or Windows restarts.
# A hidden wsl.exe keep-alive stops the WSL idle shutdown.
# Scripts read the values with: source scout/ops/lib/bw-env.sh
# The owner types the master password and the 2FA code. An agent never types them.
set -euo pipefail

FOLDER="${SCOUT_BW_FOLDER:-AiAutomation}"
RUN_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
OUT="$RUN_DIR/scout-secrets.env"
FILES="$RUN_DIR/scout-secrets.d"
DISTRO="${WSL_DISTRO_NAME:-Ubuntu-24.04}"
# The keep-alive is a sleep with this unique length (about 100 years). pgrep finds it by this command line.
KEEPALIVE="/bin/sleep 3153600000"

die() {
  echo "bw-load: $*" >&2
  exit 1
}

keepalive_running() {
  pgrep -fx "$KEEPALIVE" >/dev/null 2>&1
}

start_keepalive() {
  keepalive_running && return 0
  command -v powershell.exe >/dev/null 2>&1 || {
    echo "bw-load: powershell.exe is not available. WSL can stop when it is idle. Then the RAM files are lost." >&2
    return 0
  }
  # Windows owns this wsl.exe process. It stays until Windows restarts or the user signs out.
  powershell.exe -NoProfile -NonInteractive -Command \
    "Start-Process -WindowStyle Hidden -FilePath wsl.exe -ArgumentList '-d','$DISTRO','--exec','/bin/sleep','3153600000'" \
    >/dev/null
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    keepalive_running && return 0
    sleep 1
  done
  echo "bw-load: The keep-alive did not start. WSL can stop when it is idle." >&2
}

show_status() {
  if [[ -s $OUT ]]; then
    echo "RAM file: $OUT (made $(date -r "$OUT" '+%Y-%m-%d %H:%M'))"
    echo "Loaded variables: $(sed -n 's/^export \([A-Z_][A-Z0-9_]*\)=.*/\1/p' "$OUT" | tr '\n' ' ')"
  else
    echo "No secrets are loaded. Run scout/ops/local/bw-load.sh in a terminal."
  fi
  if keepalive_running; then echo "Keep-alive: running"; else echo "Keep-alive: not running"; fi
  echo "Vault: $(bw status 2>/dev/null | jq -r '.status // "unknown"')"
}

# Make a variable name: upper case, "_" for each other character, no leading digit.
to_var() {
  local v
  v="$(printf '%s' "$1" | tr '[:lower:]' '[:upper:]' | tr -c 'A-Z0-9' '_' | tr -s '_')"
  v="${v#_}"
  v="${v%_}"
  [[ $v =~ ^[0-9] ]] && v="S_$v"
  printf '%s' "$v"
}

case "${1:-}" in
  --status)
    show_status
    exit 0
    ;;
  --clear)
    rm -rf "$OUT" "$FILES"
    pkill -fx "$KEEPALIVE" 2>/dev/null || true
    bw lock >/dev/null 2>&1 || true
    echo "The RAM files are deleted and the vault is locked."
    exit 0
    ;;
  "") ;;
  *) die "Unknown option $1. Use --status or --clear." ;;
esac

command -v bw >/dev/null 2>&1 || die "The Bitwarden CLI (bw) is not installed."
command -v jq >/dev/null 2>&1 || die "jq is not installed."
[[ -d $RUN_DIR ]] || die "The RAM folder $RUN_DIR is missing."
[[ "$(findmnt -n -o FSTYPE --target "$RUN_DIR")" == tmpfs ]] || die "$RUN_DIR is not a RAM file system (tmpfs)."
[[ -t 0 ]] || die "Run this script in a terminal. It asks for the master password."

status="$(bw status | jq -r '.status')"
case "$status" in
  unauthenticated)
    echo "Log in to Bitwarden. Type your email, master password and 2FA code."
    session="$(bw login --raw)"
    ;;
  locked)
    echo "Unlock Bitwarden. Type your master password."
    session="$(bw unlock --raw)"
    ;;
  unlocked)
    session="${BW_SESSION:-}"
    [[ -n $session ]] || session="$(bw unlock --raw)"
    ;;
  *) die "Unknown Bitwarden status: $status." ;;
esac
[[ -n $session ]] || die "Bitwarden gave no session. Nothing is loaded."
trap 'bw lock >/dev/null 2>&1 || true' EXIT

bw sync --session "$session" >/dev/null
folder_id="$(bw list folders --search "$FOLDER" --session "$session" |
  jq -r --arg n "$FOLDER" '[.[] | select(.name == $n)] | if length == 1 then .[0].id else empty end')"
[[ -n $folder_id ]] || die "Bitwarden has no single folder with the name $FOLDER. Nothing is loaded."
items="$(bw list items --folderid "$folder_id" --session "$session")"

umask 077
tmp="$(mktemp "$RUN_DIR/scout-secrets.XXXXXX")"
tmp_files="$(mktemp -d "$RUN_DIR/scout-secrets-d.XXXXXX")"
trap 'rm -rf "$tmp" "$tmp_files"; bw lock >/dev/null 2>&1 || true' EXIT
declare -A seen=()
loaded=()
skipped=()

put() { # put NAME VALUE
  if [[ -n ${seen[$1]:-} ]]; then
    skipped+=("$1 (the name is used two times)")
    return 0
  fi
  seen[$1]=1
  printf 'export %s=%q\n' "$1" "$2" >>"$tmp"
  loaded+=("$1")
}

count="$(jq 'length' <<<"$items")"
for ((i = 0; i < count; i++)); do
  item="$(jq -c ".[$i]" <<<"$items")"
  name="$(jq -r '.name' <<<"$item")"
  var="$(to_var "$(jq -r '((.fields // []) | map(select(.name == "env")) | .[0].value) // .name' <<<"$item")")"
  if [[ -z $var ]]; then
    skipped+=("item \"$name\" (no usable name)")
    continue
  fi
  value="$(jq -r '[.login.password, .sshKey.privateKey, .notes] | map(select(. != null and . != "")) | .[0] // empty' <<<"$item")"
  [[ -n $value ]] && put "$var" "$value"
  # Text (0) and hidden (1) custom fields, except "env".
  while IFS=$'\t' read -r fname fvalue_b64; do
    [[ -n $fname ]] || continue
    put "${var}_$(to_var "$fname")" "$(base64 -d <<<"$fvalue_b64")"
  done < <(jq -r '(.fields // [])[] | select((.type == 0 or .type == 1) and .name != "env" and .value != null)
    | [.name, (.value | @base64)] | @tsv' <<<"$item")
  # Attachments go to RAM files.
  n=0
  item_id="$(jq -r '.id' <<<"$item")"
  while IFS=$'\t' read -r aid afile; do
    [[ -n $aid ]] || continue
    afile="$(basename "$afile")"
    mkdir -p "$tmp_files/$var"
    bw get attachment "$aid" --itemid "$item_id" --output "$tmp_files/$var/$afile" --session "$session" >/dev/null
    chmod 600 "$tmp_files/$var/$afile"
    n=$((n + 1))
    [[ $n -eq 1 ]] && put "${var}_FILE" "$FILES/$var/$afile"
    put "${var}_FILE_$(to_var "$afile")" "$FILES/$var/$afile"
  done < <(jq -r '(.attachments // [])[] | [.id, .fileName] | @tsv' <<<"$item")
  [[ -n $value || $n -gt 0 ]] || skipped+=("item \"$name\" (no password, key, note or file)")
done
unset items item value session

rm -rf "$FILES"
mv "$tmp_files" "$FILES"
mv -f "$tmp" "$OUT"
chmod 600 "$OUT"
chmod 700 "$FILES"
trap - EXIT
bw lock >/dev/null 2>&1 || true
start_keepalive

echo "Loaded ${#loaded[@]} variables from the folder $FOLDER: ${loaded[*]:-none}"
if ((${#skipped[@]})); then
  echo "Skipped:"
  printf '  %s\n' "${skipped[@]}"
fi
echo "The vault is locked again. The values stay in RAM until WSL stops or Windows restarts."
