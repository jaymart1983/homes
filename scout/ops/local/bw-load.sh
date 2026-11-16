#!/usr/bin/env bash
# Load the Scout machine secrets from the Bitwarden folder "AiAutomation" into RAM (HANDOFF.md section 6.1).
#
# Usage:
#   scout/ops/local/bw-load.sh           Log in or unlock, load each item of the folder, then lock the vault.
#   scout/ops/local/bw-load.sh --status     Show the loaded variable names. Never show a value.
#   scout/ops/local/bw-load.sh --inventory  Show each item: variables, type, field and file names, notes. No values.
#   scout/ops/local/bw-load.sh --clear      Delete the RAM files, stop the keep-alive and lock the vault.
#
# The folder holds Scout credentials and generic credentials. Each item gives one or more variables:
#   - The variable name is the custom field "env" of the item. Without that field it is the item name in
#     upper case, with "_" for each other character. Example: "Cloudflare API" gives CLOUDFLARE_API.
#   - The value depends on the item type: login gives the password, SSH key gives the private key,
#     secure note without fields and files gives the note. Other notes are descriptions, not values.
#   - A login user name gives <NAME>_USERNAME.
#   - Each other text or hidden custom field gives <NAME>_<FIELD>. Example: a field "alias" gives <NAME>_ALIAS.
#   - Each attachment (for example a signing key file) goes to a RAM file. <NAME>_FILE holds its path.
#     More attachments also give <NAME>_FILE_<FILENAME>.
#
# The values go to $XDG_RUNTIME_DIR/scout-secrets.env and the files to $XDG_RUNTIME_DIR/scout-secrets.d
# (tmpfs, mode 600). The inventory (names and notes, no values) goes to $XDG_RUNTIME_DIR/scout-secrets.inventory.
# No secret goes to a disk. They stay until WSL stops or Windows restarts.
# A hidden wsl.exe keep-alive stops the WSL idle shutdown.
# Scripts read the values with: source scout/ops/lib/bw-env.sh
# The owner types the master password and the 2FA code. An agent never types them.
set -euo pipefail

FOLDER="${SCOUT_BW_FOLDER:-AiAutomation}"
RUN_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
OUT="$RUN_DIR/scout-secrets.env"
FILES="$RUN_DIR/scout-secrets.d"
INV="$RUN_DIR/scout-secrets.inventory"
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

# Ask for the master password. Show one "*" for each character. Backspace removes one character.
# With --password-stdin, read the password as one line from stdin (the Windows dialog bw-unlock.ps1 sends it).
# Then unlock with the password in an environment variable of the bw process only.
unlock() {
  local c pw=""
  if ((PW_STDIN)); then
    IFS= read -r pw || true
    pw="${pw%$'\r'}"
  else
    printf 'Bitwarden master password: ' >/dev/tty
    while IFS= read -r -s -n 1 c </dev/tty; do
      [[ -z $c ]] && break
      if [[ $c == $'\x7f' || $c == $'\b' ]]; then
        if [[ -n $pw ]]; then
          pw="${pw%?}"
          printf '\b \b' >/dev/tty
        fi
      else
        pw+="$c"
        printf '*' >/dev/tty
      fi
    done
    printf '\n' >/dev/tty
  fi
  session="$(BW_PW="$pw" bw unlock --passwordenv BW_PW --raw)" || session=""
  pw=""
}

PW_STDIN=0

case "${1:-}" in
  --status)
    show_status
    exit 0
    ;;
  --inventory)
    [[ -s $INV ]] || die "No inventory. Run scout/ops/local/bw-load.sh in a terminal."
    cat "$INV"
    exit 0
    ;;
  --clear)
    rm -rf "$OUT" "$FILES" "$INV"
    pkill -fx "$KEEPALIVE" 2>/dev/null || true
    bw lock >/dev/null 2>&1 || true
    echo "The RAM files are deleted and the vault is locked."
    exit 0
    ;;
  --password-stdin) PW_STDIN=1 ;;
  "") ;;
  *) die "Unknown option $1. Use --status, --inventory, --clear or --password-stdin." ;;
esac

command -v bw >/dev/null 2>&1 || die "The Bitwarden CLI (bw) is not installed."
command -v jq >/dev/null 2>&1 || die "jq is not installed."
[[ -d $RUN_DIR ]] || die "The RAM folder $RUN_DIR is missing."
[[ "$(findmnt -n -o FSTYPE --target "$RUN_DIR")" == tmpfs ]] || die "$RUN_DIR is not a RAM file system (tmpfs)."
((PW_STDIN)) || [[ -t 0 ]] || die "Run this script in a terminal, or use --password-stdin."

status="$(bw status | jq -r '.status')"
case "$status" in
  unauthenticated)
    ((PW_STDIN)) && die "Bitwarden is logged out. Log in one time in a terminal: scout-bw-load"
    echo "Log in to Bitwarden. Type your email, master password and 2FA code."
    session="$(bw login --raw)"
    ;;
  locked)
    unlock
    ;;
  unlocked)
    session="${BW_SESSION:-}"
    [[ -n $session ]] || unlock
    ;;
  *) die "Unknown Bitwarden status: $status." ;;
esac
[[ -n $session ]] || die "Bitwarden gave no session. Nothing is loaded."
trap 'bw lock >/dev/null 2>&1 || true' EXIT

bw sync --session "$session" >/dev/null
folder_id="$(bw list folders --search "$FOLDER" --session "$session" |
  jq -r --arg n "$FOLDER" '[.[] | select(.name == $n)] | if length == 1 then .[0].id else empty end')"
[[ -n $folder_id ]] || die "Bitwarden has no single folder with the name $FOLDER. Nothing is loaded."

# Save pending secrets. The lead agent writes each new credential that it makes to
# $RUN_DIR/scout-pending/<item name>.secret (mode 600, RAM). After the unlock, each file becomes a login item
# in the folder (the value is the password). Then the file is deleted. An item with the same name is not changed.
PENDING="$RUN_DIR/scout-pending"
if compgen -G "$PENDING/*.secret" >/dev/null; then
  template="$(bw get template item --session "$session")"
  for pf in "$PENDING"/*.secret; do
    pname="$(basename "$pf" .secret)"
    if bw list items --folderid "$folder_id" --search "$pname" --session "$session" |
      jq -e --arg n "$pname" 'any(.[]; .name == $n)' >/dev/null; then
      echo "Pending secret \"$pname\": an item with this name exists. The item is not changed."
      continue
    fi
    # An optional file <item name>.user gives the user name (for example an access key ID).
    puf="${pf%.secret}.user"
    puser=""
    [[ -f $puf ]] && puser="$(cat "$puf")"
    PVAL="$(cat "$pf")" PUSER="$puser" jq --arg n "$pname" --arg f "$folder_id" --arg d "$(date +%F)" '
      .name = $n | .folderId = $f | .type = 1 | .favorite = false | .fields = [] | .collectionIds = []
      | .notes = "Saved by the lead agent on \($d)."
      | .login = {username: (if env.PUSER == "" then null else env.PUSER end), uris: [], totp: null,
                  password: env.PVAL}' <<<"$template" |
      bw encode | bw create item --session "$session" >/dev/null
    rm -f -- "${pf:?}" "${puf:?}"
    echo "Saved the pending secret \"$pname\" in $FOLDER."
  done
fi
items="$(bw list items --folderid "$folder_id" --session "$session")"

umask 077
tmp="$(mktemp "$RUN_DIR/scout-secrets.XXXXXX")"
tmp_files="$(mktemp -d "$RUN_DIR/scout-secrets-d.XXXXXX")"
tmp_inv="$(mktemp "$RUN_DIR/scout-secrets-inv.XXXXXX")"
trap 'rm -rf "$tmp" "$tmp_files" "$tmp_inv"; bw lock >/dev/null 2>&1 || true' EXIT
declare -A seen=()
loaded=()
skipped=()

# A Bitwarden text field holds one line. A key in PEM layout (SSH or TLS key) loses its line breaks there.
# Put them back: the BEGIN line, the body in lines of 70 characters (64 for other PEM types), the END line.
# Any other value comes back with no change.
fix_pem() {
  local v="$1" head foot body width=64
  if [[ $v != *$'\n'* && $v =~ ^(-----BEGIN\ [A-Z0-9\ ]+-----)\ *(.+[^\ ])\ *(-----END\ [A-Z0-9\ ]+-----)$ ]]; then
    head="${BASH_REMATCH[1]}" body="${BASH_REMATCH[2]// /}" foot="${BASH_REMATCH[3]}"
    [[ $head == *OPENSSH* ]] && width=70
    printf '%s\n%s\n%s\n' "$head" "$(fold -w "$width" <<<"$body")" "$foot"
  else
    printf '%s' "$v"
  fi
}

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
  # The value depends on the item type: 1 login (password), 2 secure note (note), 5 SSH key (private key).
  # On other types the note is a description for people and agents. It is not a value.
  type="$(jq -r '.type' <<<"$item")"
  case "$type" in
    1) value="$(jq -r '.login.password // empty' <<<"$item")" src=password ;;
    2)
      # A secure note with custom fields or attachments keeps its values there. Its note is a description.
      if jq -e '((.fields // []) | map(select(.name != "env")) | length) + ((.attachments // []) | length) > 0' \
        <<<"$item" >/dev/null; then
        value="" src=none
      else
        value="$(jq -r '.notes // empty' <<<"$item")" src=note
      fi
      ;;
    5) value="$(jq -r '.sshKey.privateKey // empty' <<<"$item")" src="SSH private key" ;;
    *) value="" src=none ;;
  esac
  [[ -n $value ]] && put "$var" "$value"
  user="$(jq -r '.login.username // empty' <<<"$item")"
  [[ -n $user ]] && put "${var}_USERNAME" "$user"
  # Text (0) and hidden (1) custom fields, except "env".
  fields=()
  while IFS=$'\t' read -r fname fvalue_b64; do
    [[ -n $fname ]] || continue
    put "${var}_$(to_var "$fname")" "$(fix_pem "$(base64 -d <<<"$fvalue_b64")")"
    fields+=("${var}_$(to_var "$fname")")
  done < <(jq -r '(.fields // [])[] | select((.type == 0 or .type == 1) and .name != "env" and .value != null)
    | [.name, (.value | @base64)] | @tsv' <<<"$item")
  # Attachments go to RAM files.
  n=0
  files=()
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
    files+=("$afile")
  done < <(jq -r '(.attachments // [])[] | [.id, .fileName] | @tsv' <<<"$item")
  [[ -n $value || -n $user || $n -gt 0 || ${#fields[@]} -gt 0 ]] ||
    skipped+=("item \"$name\" (no value, user name, field or file)")
  # The inventory holds names and descriptions only. It never holds a value.
  {
    printf '%s\n' "$var"
    printf '  item: %s (type %s)\n' "$name" "$type"
    printf '  value: %s\n' "$([[ -n $value ]] && echo "$src" || echo none)"
    [[ -n $user ]] && printf '  user name: %s_USERNAME\n' "$var"
    ((${#fields[@]})) && printf '  fields: %s\n' "${fields[*]}"
    ((${#files[@]})) && printf '  files: %s\n' "${files[*]}"
    if [[ $src != note ]]; then
      jq -r '.notes // empty | gsub("[\r\n]+"; " ") | if length > 400 then .[0:400] + "..." else . end
        | select(length > 0) | "  notes: " + .' <<<"$item"
    fi
  } >>"$tmp_inv"
done
unset items item value user session

rm -rf "$FILES"
mv "$tmp_files" "$FILES"
mv -f "$tmp" "$OUT"
mv -f "$tmp_inv" "$INV"
chmod 600 "$OUT" "$INV"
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
