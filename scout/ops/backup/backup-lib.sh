#!/usr/bin/env bash
# Helpers for backup.sh and restore-test.sh. Source this file after lib/common.sh. Do not run it.

# GNU date reads a date with -d. On a Mac test machine, gdate is GNU date.
DATE_BIN="$(command -v gdate || command -v date)"

# SQL that prints the row count of each table as one line of JSON, with sorted keys.
# jsonb prints the keys in a fixed order, so two equal results give the same text.
# shellcheck disable=SC2034
COUNT_SQL="SELECT coalesce(jsonb_object_agg(t.name, t.n), '{}'::jsonb)::text FROM (
  SELECT format('%I.%I', schemaname, tablename) AS name,
         (xpath('/row/n/text()', query_to_xml(format('SELECT count(*) AS n FROM %I.%I', schemaname, tablename), false, true, '')))[1]::text::bigint AS n
    FROM pg_tables
   WHERE schemaname NOT IN ('pg_catalog', 'information_schema')) t;"

encrypt_to() {
  # Encrypt stdin into the file $1 with the passphrase file.
  openssl enc -aes-256-cbc -salt -pbkdf2 -iter 600000 -md sha256 \
    -pass "file:$SCOUT_BACKUP_PASSPHRASE_FILE" -out "$1"
}

decrypt_from() {
  # Decrypt the file $1 to stdout with the passphrase file.
  openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -md sha256 \
    -pass "file:$SCOUT_BACKUP_PASSPHRASE_FILE" -in "$1"
}

sha256_of() { openssl dgst -sha256 -r "$1" | cut -d' ' -f1; }
size_of() { wc -c <"$1" | tr -d '[:space:]'; }

list_stamps_local() {
  # Print the stamps of the complete sets in folder $1, newest first. A complete set has a manifest.
  local f
  for f in "$1"/scout-*.manifest; do
    [[ -e "$f" ]] || continue
    f="$(basename "$f")"
    f="${f#scout-}"
    printf '%s\n' "${f%.manifest}"
  done | grep -E '^[0-9]{8}T[0-9]{6}Z$' | sort -r || true
}

retention_keep() {
  # Read stamps (newest first) on stdin. Print the stamps to keep:
  # the newest set of each of the 7 newest days, the 4 newest ISO weeks and the 6 newest months.
  local s day week month
  local -A seen_day=() seen_week=() seen_month=() keep=()
  local n_day=0 n_week=0 n_month=0
  while IFS= read -r s; do
    [[ "$s" =~ ^[0-9]{8}T[0-9]{6}Z$ ]] || continue
    day="${s:0:8}"
    month="${s:0:6}"
    week="$("$DATE_BIN" -u -d "${s:0:4}-${s:4:2}-${s:6:2}" +%G-%V)"
    if [[ -z "${seen_day[$day]:-}" ]]; then
      seen_day[$day]=1
      if ((n_day < 7)); then
        keep[$s]=1
        n_day=$((n_day + 1))
      fi
    fi
    if [[ -z "${seen_week[$week]:-}" ]]; then
      seen_week[$week]=1
      if ((n_week < 4)); then
        keep[$s]=1
        n_week=$((n_week + 1))
      fi
    fi
    if [[ -z "${seen_month[$month]:-}" ]]; then
      seen_month[$month]=1
      if ((n_month < 6)); then
        keep[$s]=1
        n_month=$((n_month + 1))
      fi
    fi
  done
  for s in "${!keep[@]}"; do printf '%s\n' "$s"; done | sort -r
}

blog_enabled() {
  # True if the table ops.backup_log exists in the database. Before the first migration it does not exist.
  [[ "$(db_psql "$SCOUT_DB_NAME" -At -c "SELECT to_regclass('ops.backup_log') IS NOT NULL" 2>/dev/null || true)" == "t" ]]
}

blog_start() {
  # Insert a row in ops.backup_log. Arguments: kind, target. Print the row ID, or nothing if the table does not exist.
  if ! blog_enabled; then
    log "The table ops.backup_log does not exist. The script writes no log row."
    return 0
  fi
  db_psql "$SCOUT_DB_NAME" -At -c \
    "INSERT INTO ops.backup_log (kind, target) VALUES ($(sql_quote "$1"), $(sql_quote "$2")) RETURNING id" |
    head -1
}

blog_finish() {
  # Complete a row. Arguments: id, outcome, file name, size, sha256, row counts (JSON), error text.
  local id="$1"
  [[ -n "$id" ]] || return 0
  db_psql "$SCOUT_DB_NAME" -At -o /dev/null -c \
    "UPDATE ops.backup_log SET finished_at = now(), outcome = $(sql_quote "$2"),
       file_name = $(sql_quote "$3"), size_bytes = $(sql_quote "$4")::bigint, sha256 = $(sql_quote "$5"),
       row_counts = nullif($(sql_quote "${6:-}"), '')::jsonb, error = $(sql_quote "$7")
     WHERE id = $id"
}

blog_fail_open() {
  # Mark the row $1 as failed with the text $2, if the row has no outcome yet.
  local id="$1"
  [[ -n "$id" ]] || return 0
  db_psql "$SCOUT_DB_NAME" -At -o /dev/null -c \
    "UPDATE ops.backup_log SET finished_at = now(), outcome = 'error', error = $(sql_quote "$2")
     WHERE id = $id AND outcome IS NULL" || true
}

dump_db_snapshot() {
  # Dump the database into the encrypted file $1. Count the rows in the same snapshot as pg_dump.
  # Print the row counts as JSON.
  local out="$1" ctr snap="" counts="" in_fd out_fd pid
  ctr="$(db_ctr)"
  coproc SNAP { docker exec -i "$ctr" psql -X -q -At -v ON_ERROR_STOP=1 -U "$SCOUT_DB_SUPERUSER" -d "$SCOUT_DB_NAME"; }
  in_fd="${SNAP[1]}"
  out_fd="${SNAP[0]}"
  pid="$SNAP_PID"
  printf '%s\n' "BEGIN ISOLATION LEVEL REPEATABLE READ, READ ONLY;" "SELECT pg_export_snapshot();" >&"$in_fd"
  read -r -t 60 snap <&"$out_fd" || die "The snapshot session gave no snapshot name in 60 seconds."
  [[ "$snap" =~ ^[0-9A-Fa-f-]+$ ]] || die "The snapshot session gave a bad snapshot name."
  docker exec "$ctr" pg_dump -U "$SCOUT_DB_SUPERUSER" -d "$SCOUT_DB_NAME" -Fc --snapshot="$snap" | encrypt_to "$out"
  printf '%s\n' "$COUNT_SQL" >&"$in_fd"
  read -r -t 900 counts <&"$out_fd" || die "The row count query gave no result in 900 seconds."
  printf 'COMMIT;\n' >&"$in_fd"
  eval "exec ${in_fd}>&-"
  wait "$pid" || die "The snapshot session failed."
  [[ "$counts" == "{"* ]] || die "The row count query gave a bad result."
  printf '%s\n' "$counts"
}

manifest_value() {
  # Print the value of key $2 in the manifest file $1.
  sed -n "s/^$2=//p" "$1" | head -1
}
