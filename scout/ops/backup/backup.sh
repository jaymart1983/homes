#!/usr/bin/env bash
# Encrypted backup of the Scout database on the host (proposal-data-first.md 12.2, judge must_fix: backup).
#
# DB-BACKUP (2026-11-16): the scheduled backup is now the worker job ops.db_backup. The admin sets it in
# Admin > Settings > Backups (scout/ops/runbooks/db-backup.md). Do not schedule this script in Unraid User Scripts.
# This script stays the manual tool and the predeploy step: deploy.sh calls "backup.sh --predeploy".
#
# Usage:
#   backup.sh               Dump, encrypt, verify, copy to the remote, prune. Manual use only.
#   backup.sh --local-only  Same, but no remote copy and no remote prune.
#   backup.sh --predeploy   Dump into the folder predeploy/ only. Keep the newest 5. deploy.sh calls this.
#   backup.sh --prune-only  Prune the local folder and the remote. Make no dump.
#
# What the script does:
#   1. It runs pg_dump and pg_dumpall --globals-only inside the db container, as the superuser, over the local socket.
#      The worker holds no credential for this. The dump includes the schema auth and the roles.
#   2. It counts the rows of each table in the same snapshot as pg_dump. restore-test.sh compares these counts.
#   3. It encrypts each file with openssl (AES-256-CBC, PBKDF2 with 600,000 rounds) and the passphrase file.
#      A plain dump never touches the disk.
#   4. It also encrypts a tar of the env folder and the secrets folder (without the passphrase file).
#      With mail (work package M1), it also dumps the database stalwart and encrypts a tar of $SCOUT_MAIL_DIR/etc.
#   5. It checks the encrypted dump with pg_restore --list. It writes a manifest with the SHA-256 of each file.
#   6. It copies the set to the rclone remote (R2) and checks the copy.
#   7. It keeps 7 daily, 4 weekly and 6 monthly sets, in the local folder and on the remote.
#   8. It writes one row in ops.backup_log for each step.
#
# Settings: see scout/ops/env/host.env.example.
set -euo pipefail
SCRIPT_NAME="backup"
# shellcheck source=../lib/common.sh
source "$(dirname "$0")/../lib/common.sh"
# shellcheck source=backup-lib.sh
source "$(dirname "$0")/backup-lib.sh"
load_host_env

mode="nightly"
case "${1:-}" in
  "") ;;
  --local-only) mode="local" ;;
  --predeploy) mode="predeploy" ;;
  --prune-only) mode="prune" ;;
  *) die "Unknown option '$1'. Use --local-only, --predeploy or --prune-only." ;;
esac

if ! try_lock; then
  # Write an error row so that a monitor sees the missed backup. The insert needs no lock.
  lock_kind="dump"
  [[ "$mode" == "prune" ]] && lock_kind="prune"
  lock_row="$(blog_start "$lock_kind" local || true)"
  blog_fail_open "$lock_row" "No lock. $LOCK_ERROR"
  die "$LOCK_ERROR"
fi

daily_dir="$SCOUT_BACKUP_DIR/daily"
pre_dir="$SCOUT_BACKUP_DIR/predeploy"
remote="${SCOUT_BACKUP_REMOTE%/}"
mkdir -p "$daily_dir" "$pre_dir"
chmod 700 "$SCOUT_BACKUP_DIR" "$daily_dir" "$pre_dir" 2>/dev/null || true

prune_local() {
  # Remove the local sets that the retention rule does not keep. Argument: folder, rule (gfs or last5).
  local dir="$1" rule="$2" stamps keep removed=0 s row
  row="$(blog_start prune local)"
  stamps="$(list_stamps_local "$dir")"
  if [[ "$rule" == "gfs" ]]; then
    keep="$(retention_keep <<<"$stamps")"
  else
    keep="$(head -5 <<<"$stamps")"
  fi
  for s in $stamps; do
    if ! grep -qx "$s" <<<"$keep"; then
      rm -f "$dir/scout-$s".*
      removed=$((removed + 1))
    fi
  done
  log "Local prune in $dir: removed $removed set(s), kept $(grep -c . <<<"$keep" || true)."
  blog_finish "$row" ok "removed $removed set(s) in $(basename "$dir")" "" "" "" ""
}

prune_remote() {
  # One listing and one delete call. The remote can hold many files.
  local files stamps keep removed=0 s row list
  row="$(blog_start prune "$SCOUT_BACKUP_REMOTE_TARGET")"
  files="$("$RCLONE" lsf --files-only "$remote/daily/" | grep -E '^scout-[0-9]{8}T[0-9]{6}Z\.' || true)"
  stamps="$(sed -n 's/^scout-\([0-9]\{8\}T[0-9]\{6\}Z\)\..*/\1/p' <<<"$files" | sort -ru)"
  keep="$(retention_keep <<<"$stamps")"
  list="$(mktemp "$SCOUT_BACKUP_DIR/.prune-list.XXXXXX")"
  on_exit "rm -f '$list'"
  for s in $stamps; do
    if ! grep -qx "$s" <<<"$keep"; then
      grep -F "scout-$s." <<<"$files" >>"$list" || true
      removed=$((removed + 1))
    fi
  done
  if [[ -s "$list" ]]; then
    "$RCLONE" delete --files-from-raw "$list" "$remote/daily/"
  fi
  log "Remote prune in $remote/daily: removed $removed set(s), kept $(grep -c . <<<"$keep" || true)."
  blog_finish "$row" ok "removed $removed set(s) in remote daily" "" "" "" ""
}

if [[ "$mode" == "prune" ]]; then
  prune_local "$daily_dir" gfs
  prune_local "$pre_dir" last5
  [[ -n "$remote" ]] && prune_remote
  exit 0
fi

[[ -s "$SCOUT_BACKUP_PASSPHRASE_FILE" ]] || die "The passphrase file $SCOUT_BACKUP_PASSPHRASE_FILE is missing or empty."

out_dir="$daily_dir"
[[ "$mode" == "predeploy" ]] && out_dir="$pre_dir"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
base="$out_dir/scout-$stamp"
[[ -e "$base.manifest" ]] && die "The set $base exists. Wait one second and run the script again."
work="$(mktemp -d "$out_dir/.work-$stamp.XXXXXX")"
on_exit "rm -rf '$work'"

ROW_LOCAL="$(blog_start dump local)"
on_exit 'blog_fail_open "$ROW_LOCAL" "The backup script stopped before the end. Read the script log."'

log "Dump database $SCOUT_DB_NAME and the roles. Write the encrypted set $base.*"
counts="$(dump_db_snapshot "$work/scout-$stamp.dump.enc")"
docker exec "$(db_ctr)" pg_dumpall -U "$SCOUT_DB_SUPERUSER" --globals-only | encrypt_to "$work/scout-$stamp.globals.sql.enc"

# Mail (work package M1): the database stalwart holds all mail. The folder etc holds config.json.
# Both exist only after scout/ops/mail/stalwart/apply-config.sh ran one time.
if [[ "$(db_psql postgres -At -c "SELECT 1 FROM pg_database WHERE datname = 'stalwart'")" == "1" ]]; then
  log "Dump database stalwart (mail)."
  docker exec "$(db_ctr)" pg_dump -U "$SCOUT_DB_SUPERUSER" -Fc stalwart | encrypt_to "$work/scout-$stamp.stalwart.pgdump.enc"
  mail_entries="$(decrypt_from "$work/scout-$stamp.stalwart.pgdump.enc" | docker exec -i "$(db_ctr)" pg_restore --list | grep -c ';' || true)"
  [[ "$mail_entries" -gt 0 ]] || die "pg_restore --list found no entries in the dump of the database stalwart."
fi
mail_dir="${SCOUT_MAIL_DIR:-/mnt/user/appdata/scout/mail}"
if [[ -d "$mail_dir/etc" ]]; then
  tar -C "$mail_dir" -cf - etc | encrypt_to "$work/scout-$stamp.mail-etc.tar.enc"
fi

# The env files and the file secrets. The passphrase file stays out: it must never be in the set that it protects.
cfg_parent="$(dirname "$SCOUT_ENV_DIR")"
cfg_items=()
[[ -d "$SCOUT_ENV_DIR" ]] && cfg_items+=("$(basename "$SCOUT_ENV_DIR")")
if [[ -d "$SCOUT_SECRETS_DIR" && "$(dirname "$SCOUT_SECRETS_DIR")" == "$cfg_parent" ]]; then
  cfg_items+=("$(basename "$SCOUT_SECRETS_DIR")")
fi
if [[ ${#cfg_items[@]} -gt 0 ]]; then
  tar -C "$cfg_parent" --exclude "$(basename "$SCOUT_BACKUP_PASSPHRASE_FILE")" -cf - "${cfg_items[@]}" |
    encrypt_to "$work/scout-$stamp.config.tar.enc"
fi

log "Check the encrypted dump with pg_restore --list."
entries="$(decrypt_from "$work/scout-$stamp.dump.enc" | docker exec -i "$(db_ctr)" pg_restore --list | grep -c ';' || true)"
[[ "$entries" -gt 0 ]] || die "pg_restore --list found no entries in the new dump."
log "pg_restore --list read $entries lines."

server_version="$(db_psql "$SCOUT_DB_NAME" -At -c 'SHOW server_version' | tr -d '[:space:]')"
{
  echo "stamp=$stamp"
  echo "database=$SCOUT_DB_NAME"
  echo "server_version=$server_version"
  echo "mode=$mode"
  for f in "$work"/scout-"$stamp".*.enc; do
    echo "file=$(basename "$f") $(sha256_of "$f") $(size_of "$f")"
  done
  echo "row_counts=$counts"
} >"$work/scout-$stamp.manifest"

# Move the files into place. The manifest moves last, so a set with a manifest is complete.
for f in "$work"/scout-"$stamp".*.enc; do mv "$f" "$out_dir/"; done
mv "$work/scout-$stamp.manifest" "$out_dir/"
chmod 600 "$base".*

dump_file="$base.dump.enc"
blog_finish "$ROW_LOCAL" ok "$(basename "$dump_file")" "$(size_of "$dump_file")" "$(sha256_of "$dump_file")" "$counts" ""
ROW_LOCAL=""
log "Local set complete: $(basename "$base") ($(size_of "$dump_file") bytes in the dump)."

if [[ "$mode" == "nightly" && -n "$remote" ]]; then
  ROW_REMOTE="$(blog_start dump "$SCOUT_BACKUP_REMOTE_TARGET")"
  on_exit 'blog_fail_open "$ROW_REMOTE" "The remote copy did not finish. Read the script log."'
  log "Copy the set to $remote/daily/."
  "$RCLONE" copy --include "scout-$stamp.*" "$out_dir" "$remote/daily/"
  "$RCLONE" check --one-way --include "scout-$stamp.*" "$out_dir" "$remote/daily/"
  blog_finish "$ROW_REMOTE" ok "$(basename "$dump_file")" "$(size_of "$dump_file")" "$(sha256_of "$dump_file")" "" ""
  ROW_REMOTE=""
  log "Remote copy checked."
elif [[ "$mode" == "nightly" ]]; then
  log "SCOUT_BACKUP_REMOTE is empty. The script makes no remote copy."
fi

if [[ "$mode" == "predeploy" ]]; then
  prune_local "$pre_dir" last5
else
  prune_local "$daily_dir" gfs
  [[ "$mode" == "nightly" && -n "$remote" ]] && prune_remote
fi
# The last command: print the path of the set for the caller (deploy.sh records it).
printf '%s\n' "$base"
