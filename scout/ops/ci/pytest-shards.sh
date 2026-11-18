#!/usr/bin/env bash
# Run pytest in SHARDS processes at the same time. Each process gets a part of the test files.
# The project has no pytest-xdist. So this script splits the files, not the tests.
#
# Usage: scout/ops/ci/pytest-shards.sh [--db] TAG SHARDS PATH...
#   --db    Start an empty postgis:16-3.6 server for each process. The process gets SCOUT_TEST_PG_URL
#           and SCOUT_TEST_REQUIRE_DB=1. Each process needs its own server, because the test fixtures
#           change the cluster roles. Docker selects a free host port on 127.0.0.1 for each server.
#   TAG     Unique text for the container names (pg-TAG-1, pg-TAG-2, ...).
#   SHARDS  Number of processes. 1 runs "pytest PATH..." as before.
#   PATH    Test folders or test files, relative to the folder scout/.
# The script assigns the files by size, largest first, each to the process with the smallest total.
# It shows the output of each process. The exit code is 0 only when each process passed.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

db=0
if [[ ${1:-} == --db ]]; then
  db=1
  shift
fi
[[ $# -ge 3 ]] || fail "Usage: pytest-shards.sh [--db] TAG SHARDS PATH..."
TAG="$(tr 'A-Z_' 'a-z-' <<<"$1")"
SHARDS="$2"
shift 2
((SHARDS >= 1)) || fail "SHARDS must be 1 or more."
cd "$SCOUT_DIR"

WORK="$(mktemp -d)"
names=()
cleanup() {
  if ((${#names[@]})); then docker rm -f -v "${names[@]}" >/dev/null 2>&1 || true; fi
  rm -rf "$WORK"
}
trap cleanup EXIT

# Split the test files. Each shard i gets the file list $WORK/files.i.
declare -a total
for ((i = 1; i <= SHARDS; i++)); do
  total[i]=0
  : >"$WORK/files.$i"
done
if ((SHARDS == 1)); then
  printf '%s\n' "$@" >"$WORK/files.1"
else
  while read -r size f; do
    best=1
    for ((i = 2; i <= SHARDS; i++)); do
      if ((total[i] < total[best])); then best=$i; fi
    done
    total[best]=$((total[best] + size))
    echo "$f" >>"$WORK/files.$best"
  done < <(find "$@" -type f \( -name 'test_*.py' -o -name '*_test.py' \) -printf '%s %p\n' | sort -rn)
fi

# start_pg I: start the server of shard I. Write its URL to $WORK/url.I.
start_pg() {
  local i="$1" name="pg-$TAG-$1" pw="ci-only-$RANDOM$RANDOM" port
  docker run -d --name "$name" --platform "${PG_PLATFORM:-linux/amd64}" -p "127.0.0.1::5432" \
    -e POSTGRES_PASSWORD="$pw" "$POSTGIS_IMAGE" >/dev/null
  for _ in $(seq 1 120); do
    # The init server listens on no TCP port. A TCP probe succeeds only on the final server.
    if docker exec "$name" pg_isready -q -h 127.0.0.1 -U postgres 2>/dev/null; then
      port="$(docker port "$name" 5432/tcp | head -1 | sed 's/.*://')"
      echo "postgresql://postgres:$pw@127.0.0.1:$port/postgres" >"$WORK/url.$i"
      return 0
    fi
    sleep 1
  done
  docker logs "$name" | tail -20 >&2
  return 1
}

if ((db)); then
  for ((i = 1; i <= SHARDS; i++)); do
    names+=("pg-$TAG-$i")
    docker rm -f -v "pg-$TAG-$i" >/dev/null 2>&1 || true
  done
  pids=()
  for ((i = 1; i <= SHARDS; i++)); do
    start_pg "$i" &
    pids+=($!)
  done
  for p in "${pids[@]}"; do
    wait "$p" || fail "A test database did not start in 120 seconds."
  done
  log "$SHARDS test database(s) are ready."
fi

uv sync --locked -q
pids=()
for ((i = 1; i <= SHARDS; i++)); do
  [[ -s $WORK/files.$i ]] || continue
  mapfile -t files <"$WORK/files.$i"
  (
    if ((db)); then
      SCOUT_TEST_PG_URL="$(cat "$WORK/url.$i")"
      export SCOUT_TEST_PG_URL SCOUT_TEST_REQUIRE_DB=1
    fi
    uv run --locked pytest -q -p no:cacheprovider "${files[@]}"
  ) >"$WORK/out.$i" 2>&1 &
  pids[i]=$!
done
failed=()
for i in "${!pids[@]}"; do
  rc=0
  wait "${pids[i]}" || rc=$?
  ((SHARDS == 1)) || log "Shard $i of $SHARDS: exit $rc. $(wc -l <"$WORK/files.$i") file(s)."
  cat "$WORK/out.$i"
  ((rc == 0)) || failed+=("$i")
done
((${#failed[@]} == 0)) || fail "pytest failed in shard(s) ${failed[*]}."
