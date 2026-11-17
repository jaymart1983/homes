#!/usr/bin/env bash
# Restore test (proposal-data-first.md 12.2 step 7). Run it one time each quarter and after the first backup.
#
# Usage:
#   restore-test.sh                   Test the newest complete set in the local folder daily/.
#   restore-test.sh --set <manifest>  Test the set of this manifest file. A set of the worker backup job
#                                     (DB-BACKUP, scout/ops/runbooks/db-backup.md) has no globals file.
#                                     For such a set the script makes the Scout roles with no login.
#   restore-test.sh --from-remote     Download the newest set from the rclone remote and test it.
#
# What the script does:
#   1. It checks the SHA-256 of each file against the manifest.
#   2. It starts a scratch database container from the same image as db, with no network.
#   3. It restores the roles and the dump into the empty scratch database. The plain dump goes through a pipe only.
#   4. It counts the rows of each table and compares the counts with the counts in the manifest.
#      If the set has a dump of the database stalwart (mail, work package M1), it restores this dump into a
#      second empty scratch database. pg_restore must end with no error, and the database must have tables.
#   5. It removes the scratch container and its data volume, and writes one row in ops.backup_log (kind restore_test, target scratch).
# The script changes nothing in the live database, except the log row.
set -euo pipefail
SCRIPT_NAME="restore-test"
# shellcheck source=../lib/common.sh
source "$(dirname "$0")/../lib/common.sh"
# shellcheck source=backup-lib.sh
source "$(dirname "$0")/backup-lib.sh"
load_host_env

manifest=""
from_remote=0
case "${1:-}" in
  "") ;;
  --set)
    manifest="${2:?Give the path of a manifest file after --set.}"
    ;;
  --from-remote) from_remote=1 ;;
  *) die "Unknown option '$1'. Use --set <manifest> or --from-remote." ;;
esac

[[ -s "$SCOUT_BACKUP_PASSPHRASE_FILE" ]] || die "The passphrase file $SCOUT_BACKUP_PASSPHRASE_FILE is missing or empty."

# The work folder is on the backup share, not in /tmp. /tmp on Unraid is in RAM.
mkdir -p "$SCOUT_BACKUP_DIR"
work="$(mktemp -d "$SCOUT_BACKUP_DIR/.restore-test.XXXXXX")"
on_exit "rm -rf '$work'"

if [[ $from_remote -eq 1 ]]; then
  remote="${SCOUT_BACKUP_REMOTE%/}"
  [[ -n "$remote" ]] || die "SCOUT_BACKUP_REMOTE is empty. --from-remote needs a remote."
  stamp="$("$RCLONE" lsf --files-only --include 'scout-*.manifest' "$remote/daily/" |
    sed -n 's/^scout-\([0-9]\{8\}T[0-9]\{6\}Z\)\.manifest$/\1/p' | sort -r | head -1)"
  [[ -n "$stamp" ]] || die "The remote $remote/daily/ holds no complete set."
  log "Download the set $stamp from $remote/daily/."
  "$RCLONE" copy --include "scout-$stamp.*" "$remote/daily/" "$work/"
  manifest="$work/scout-$stamp.manifest"
elif [[ -z "$manifest" ]]; then
  stamp="$(list_stamps_local "$SCOUT_BACKUP_DIR/daily" | head -1)"
  [[ -n "$stamp" ]] || die "The folder $SCOUT_BACKUP_DIR/daily holds no complete set."
  manifest="$SCOUT_BACKUP_DIR/daily/scout-$stamp.manifest"
fi
[[ -f "$manifest" ]] || die "The manifest $manifest does not exist."
set_dir="$(dirname "$manifest")"
stamp="$(manifest_value "$manifest" stamp)"
dbname="$(manifest_value "$manifest" database)"
expected="$(manifest_value "$manifest" row_counts)"
dump="$set_dir/scout-$stamp.dump.enc"
globals="$set_dir/scout-$stamp.globals.sql.enc"
mail_dump="$set_dir/scout-$stamp.stalwart.pgdump.enc"

ROW="$(blog_start restore_test scratch)"
on_exit 'blog_fail_open "$ROW" "The restore test stopped before the end. Read the script log."'

log "Check the SHA-256 of each file of the set $stamp."
while read -r name sum size; do
  f="$set_dir/$name"
  [[ -f "$f" ]] || die "The file $name of the manifest is missing."
  [[ "$(sha256_of "$f")" == "$sum" ]] || die "The SHA-256 of $name does not agree with the manifest."
  [[ "$(size_of "$f")" == "$size" ]] || die "The size of $name does not agree with the manifest."
done < <(sed -n 's/^file=//p' "$manifest")
[[ -f "$dump" ]] || die "The set $stamp has no dump file."
# A set of the worker job (DB-BACKUP, mode=worker) has no globals file. Only a set of backup.sh has one.
if [[ ! -f "$globals" && "$(manifest_value "$manifest" mode)" != "worker" ]]; then
  die "The set $stamp has no globals file."
fi

image="$(docker inspect -f '{{.Config.Image}}' "$(db_ctr)")"
scratch="scout-restore-test-$stamp-$$"
scratch="$(tr 'A-Z' 'a-z' <<<"$scratch")"
# The image declares a volume for the data folder. The volume holds a plain copy of the restored database.
# The script gives the volume a name and removes it at the end, also when the test fails.
on_exit "docker rm -fv '$scratch' >/dev/null 2>&1; docker volume rm -f '$scratch-data' >/dev/null 2>&1"
log "Start the scratch container $scratch from $image with no network."
docker run -d --name "$scratch" --network none --platform linux/amd64 \
  -v "$scratch-data:/var/lib/postgresql/data" \
  -e POSTGRES_PASSWORD="scratch-$RANDOM$RANDOM" "$image" >/dev/null

ready=0
for _ in $(seq 1 120); do
  # The init server listens on no TCP port. A TCP probe succeeds only on the final server.
  if docker exec "$scratch" pg_isready -q -h 127.0.0.1 -U postgres 2>/dev/null; then
    ready=1
    break
  fi
  sleep 1
done
[[ $ready -eq 1 ]] || die "The scratch database did not start in 120 seconds."

if [[ -f "$globals" ]]; then
  log "Restore the roles. Errors for roles that exist in the scratch database are normal."
  decrypt_from "$globals" | docker exec -i "$scratch" psql -X -q -U postgres -d postgres >/dev/null 2>&1 || true
else
  log "The set has no globals file. Make the Scout roles with no login. The grants of the dump need them."
  docker exec -i "$scratch" psql -X -q -U postgres -d postgres -v ON_ERROR_STOP=1 >/dev/null <<'SQL'
DO $$
DECLARE r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['scout_owner', 'scout_app', 'scout_worker', 'scout_explorer', 'scout_readonly', 'scout_backup'] LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('CREATE ROLE %I NOLOGIN', r);
    END IF;
  END LOOP;
END $$;
SQL
fi

log "Restore the dump into the empty database $dbname."
docker exec "$scratch" createdb -U postgres "$dbname"
decrypt_from "$dump" | docker exec -i "$scratch" pg_restore -U postgres -d "$dbname" --exit-on-error

actual="$(docker exec -i "$scratch" psql -X -q -At -U postgres -d "$dbname" <<<"$COUNT_SQL")"
tables="$(grep -o '": ' <<<"$actual" | wc -l | tr -d '[:space:]')"
if [[ "$actual" != "$expected" ]]; then
  log "The row counts do not agree with the manifest."
  log "Manifest: $expected"
  log "Restored: $actual"
  blog_finish "$ROW" error "$(basename "$dump")" "$(size_of "$dump")" "$(sha256_of "$dump")" "$actual" \
    "The row counts of the restored database do not agree with the manifest."
  ROW=""
  die "Restore test FAILED for the set $stamp."
fi

# Mail (work package M1): the set has a dump of the database stalwart only after the mail server exists.
# The options --no-owner and --no-privileges make the restore independent of the role stalwart.
if [[ -f "$mail_dump" ]]; then
  grep -q "^file=$(basename "$mail_dump") " "$manifest" || die "The manifest does not list the file $(basename "$mail_dump")."
  log "Restore the dump of the database stalwart (mail) into the empty scratch database stalwart_restore_test."
  docker exec "$scratch" createdb -U postgres stalwart_restore_test
  mail_ok=1
  decrypt_from "$mail_dump" |
    docker exec -i "$scratch" pg_restore -U postgres -d stalwart_restore_test --no-owner --no-privileges --exit-on-error ||
    mail_ok=0
  mail_tables=0
  if [[ $mail_ok -eq 1 ]]; then
    mail_tables="$(docker exec "$scratch" psql -X -q -At -U postgres -d stalwart_restore_test \
      -c "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'" | tr -d '[:space:]')"
  fi
  if [[ $mail_ok -ne 1 || ! "$mail_tables" =~ ^[1-9][0-9]*$ ]]; then
    blog_finish "$ROW" error "$(basename "$mail_dump")" "$(size_of "$mail_dump")" "$(sha256_of "$mail_dump")" "$actual" \
      "The dump of the database stalwart does not restore, or the restored database has no table."
    ROW=""
    die "Restore test FAILED for the set $stamp: the dump of the database stalwart does not restore."
  fi
  log "The dump of the database stalwart restores with no error: $mail_tables tables."
else
  log "The set $stamp has no dump of the database stalwart. The mail restore check does not run."
fi

blog_finish "$ROW" ok "$(basename "$dump")" "$(size_of "$dump")" "$(sha256_of "$dump")" "$actual" ""
ROW=""
log "Restore test passed for the set $stamp: $tables tables, each row count agrees with the manifest."
