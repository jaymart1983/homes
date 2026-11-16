#!/usr/bin/env bash
# Load the Scout machine secrets from Bitwarden into a RAM file (HANDOFF.md section 6.2).
#
# Usage:
#   scout/ops/local/bw-load.sh           Log in or unlock, load each item, then lock the vault.
#   scout/ops/local/bw-load.sh --status  Show the loaded variable names. Never show a value.
#   scout/ops/local/bw-load.sh --clear   Delete the RAM file and stop the keep-alive.
#
# The RAM file is $XDG_RUNTIME_DIR/scout-secrets.env (tmpfs, mode 600). No secret goes to a disk.
# The file stays until WSL stops or Windows restarts. A hidden wsl.exe keep-alive stops the WSL idle shutdown.
# Scripts read the values with: source scout/ops/lib/bw-env.sh
# The owner types the master password and the 2FA code. An agent never types them.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ITEMS="${SCOUT_BW_ITEMS:-$HERE/bw-items.txt}"
RUN_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
OUT="$RUN_DIR/scout-secrets.env"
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
    echo "bw-load: powershell.exe is not available. WSL can stop when it is idle. Then the RAM file is lost." >&2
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

case "${1:-}" in
  --status)
    show_status
    exit 0
    ;;
  --clear)
    rm -f "$OUT"
    pkill -fx "$KEEPALIVE" 2>/dev/null || true
    bw lock >/dev/null 2>&1 || true
    echo "The RAM file is deleted and the vault is locked."
    exit 0
    ;;
  "") ;;
  *) die "Unknown option $1. Use --status or --clear." ;;
esac

command -v bw >/dev/null 2>&1 || die "The Bitwarden CLI (bw) is not installed."
command -v jq >/dev/null 2>&1 || die "jq is not installed."
[[ -r $ITEMS ]] || die "The item list $ITEMS is missing."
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

umask 077
tmp="$(mktemp "$RUN_DIR/scout-secrets.XXXXXX")"
loaded=()
missing=()
while IFS= read -r line || [[ -n $line ]]; do
  line="${line%%#*}"
  [[ $line =~ ^[[:space:]]*$ ]] && continue
  var="$(echo "${line%%=*}" | tr -d '[:space:]')"
  item="$(echo "${line#*=}" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')"
  [[ $var =~ ^[A-Z_][A-Z0-9_]*$ && -n $item && $line == *=* ]] || {
    rm -f "$tmp"
    die "Bad line in $ITEMS: use VARIABLE=item name."
  }
  if value="$(bw get password "$item" --session "$session" 2>/dev/null)" && [[ -n $value ]]; then
    printf 'export %s=%q\n' "$var" "$value" >>"$tmp"
    loaded+=("$var")
  else
    missing+=("$var (item \"$item\")")
  fi
done <"$ITEMS"
unset value
mv -f "$tmp" "$OUT"
chmod 600 "$OUT"

bw lock >/dev/null 2>&1 || true
unset session
start_keepalive

echo "Loaded ${#loaded[@]} secrets into $OUT: ${loaded[*]:-none}"
if ((${#missing[@]})); then
  echo "Not found in Bitwarden (add the item or fix bw-items.txt):"
  printf '  %s\n' "${missing[@]}"
fi
echo "The vault is locked again. The values stay in RAM until WSL stops or Windows restarts."
