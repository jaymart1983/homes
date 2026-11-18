#!/usr/bin/env bash
# Run all CI jobs on this computer (owner decision 2026-11-16: no paid GitHub CI).
# Each job calls the same scripts that .github/workflows/ci.yml called.
#
# The jobs run in parallel (CI_PARALLEL at a time). Each job gets its own clone of the commit, like a GitHub
# job got its own runner, so "npm ci" and "uv sync" do not collide. Each job script has its own database port.
# The jobs mail, ops and worker start the real compose.yml with its fixed mail subnets. They run one at a time.
# Runs of different commits can run at the same time with different CI_SLOT values.
#
# Usage: scout/ops/ci/local-ci.sh [--list] [JOB ...]
#   No JOB: run all jobs. --list: show the job names.
#   CI_PARALLEL     Jobs at the same time. Default: 5. Use 1 to run the jobs one after the other.
#   CI_LOG_DIR      Folder for the job logs. Default: ~/ci/logs/<short commit>.
#   CI_RUN_ID       Text for each CI_TAG. Default: <short commit>-s<slot>.
#   CI_JOB_TIMEOUT  Time limit for each job. Default: 45m.
#   CI_SLOT         Slot of this run (0 to 19). Default: 0. Two runs at the same time need different slots.
#                   ci-poll.sh uses the slots 0 to 3. An agent uses the slot of its task (4 to 19).
#   CI_E2E_WORKERS  Playwright workers of web-e2e. Default: 6.
# With CI_PARALLEL above 1, the checkout must have no changes. The job clones hold the commit only.
# Exit code 0 means each job passed.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

cd "$REPO_DIR"
sha="$(git rev-parse --short=12 HEAD)"
RUN="${CI_RUN_ID:-$sha-s${CI_SLOT:-0}}"
LOGS="${CI_LOG_DIR:-$HOME/ci/logs/$sha}"
PAR="${CI_PARALLEL:-5}"
# The scripts use CI=true for the GitHub runner settings. SCOUT_LOCAL_CI marks this computer.
export CI=true SCOUT_LOCAL_CI=1
# CI_SLOT lets runs of different commits run at the same time (scout/ops/local/ci-poll.sh).
# Each slot moves each database and test port up by 5600 + slot*1000. The ports then are above 61000, outside
# the Linux range for outgoing connections (32768 to 60999). In that range a port can be in use for a short time
# by an outgoing connection, and "docker run" then fails with "address already in use".
# Slot N also gives the mail tests their own subnets and image names. The compose jobs and the browser tests
# share a lock over all slots.
# The slots 4 to 19 move the ports down below 32768 (slot 4: about 31800, slot 19: about 16800).
SLOT="${CI_SLOT:-0}"
((SLOT >= 0 && SLOT <= 19)) || fail "CI_SLOT must be 0 to 19."
PORT_SHIFT=$((5600 + SLOT * 1000))
((SLOT <= 3)) || PORT_SHIFT=$((-23600 - (SLOT - 4) * 1000))
while IFS='=' read -r var def; do
  export "$var=$((def + PORT_SHIFT))"
done < <(grep -rhoE '\$\{[A-Z_]*PORT[A-Z_]*:-[0-9]+\}' scout/ops/ci scout/db/tests 2>/dev/null |
  sed -E 's/^\$\{([A-Z_]+):-([0-9]+)\}$/\1=\2/' | sort -u)
export SCOUT_E2E_PORT=$((55471 + PORT_SHIFT))
if ((SLOT > 3)); then
  export MAIL_API_SUBNET="10.232.$((SLOT * 2))" MAIL_INGEST_SUBNET="10.232.$((SLOT * 2 + 1))"
elif ((SLOT > 0)); then
  export MAIL_API_SUBNET="10.231.$((73 + SLOT * 10))" MAIL_INGEST_SUBNET="10.231.$((74 + SLOT * 10))"
fi
export MAIL_API_IMAGE="scout-app:m5a-s$SLOT" MAIL_INGEST_IMAGE="scout-app:m3-s$SLOT"
COMPOSE_LOCK="${CI_COMPOSE_LOCK:-$HOME/ci/state/compose.lock}"
E2E_LOCK="${CI_E2E_LOCK:-$HOME/ci/state/e2e.lock}"
# web-e2e takes the gate before it waits for E2E_LOCK. A job that starts later waits at the gate.
# Without the gate, the jobs of all slots can hold E2E_LOCK shared all the time, and web-e2e waits until the end.
E2E_GATE="${CI_E2E_GATE:-$E2E_LOCK.gate}"
E2E_WORKERS="${CI_E2E_WORKERS:-6}"
mkdir -p "$(dirname "$COMPOSE_LOCK")"

# The longest jobs come first, so that the run ends sooner. A pull request runs its jobs in this order too.
# web-e2e comes last. Its browser tests run alone (E2E_LOCK), and at the end of a run few other jobs run.
ALL_JOBS=(mail app-db ops mail-ingest worker python egress records migrations mail-api web audit mobile
  zillow overture-places osm-places place-status parcel-points clusters events news plan-db
  submissions-db chat-db secrets no-browser-source agents-repo img-proxy egress-relay mail-edge web-e2e)
# These jobs use the fixed subnets of compose.yml. They take turns with a lock.
COMPOSE_JOBS=" mail ops worker "


C=scout/ops/ci
run_job() {
  case "$1" in
    python) "$C/python.sh" ;;
    agents-repo) "$C/agents-repo.sh" ;;
    web) "$C/web.sh" ;;
    img-proxy) "$C/img-proxy.sh" ;;
    egress-relay) "$C/egress-relay.sh" ;;
    mobile) "$C/mobile.sh" ;;
    mail-edge) "$C/mail-edge.sh" ;;
    web-e2e)
      # run.sh with CI set calls "playwright install --with-deps", and that needs sudo.
      # ci-setup.sh installed the system packages once as root. So install the browser here
      # and run run.sh without CI. "--retries 1" keeps the retry that playwright.config.ts gives with CI set.
      # The install and the build run beside the other jobs. Only the browser tests take E2E_LOCK exclusive,
      # because they time out when other jobs use the CPU. They use E2E_WORKERS workers in that time.
      pw="$(sed -n 's/^PW_VERSION="\([0-9.]*\)".*/\1/p' scout/web/e2e/run.sh)"
      (cd scout/web && npm ci --no-audit --no-fund) && (cd scout && uv sync --locked) &&
        (cd scout/web && npm install --prefix e2e --no-save --no-package-lock --no-audit --no-fund \
          "@playwright/test@$pw" && e2e/node_modules/.bin/playwright install --only-shell chromium) &&
        (cd scout/web && env -u CI npm run build) &&
        flock -x "$E2E_GATE" flock -x "$E2E_LOCK" \
          env -u CI SKIP_BUILD=1 scout/web/e2e/run.sh --retries 1 --workers="$E2E_WORKERS"
      ;;
    app-db) CI_TAG="app-$RUN" "$C/app-db-tests.sh" ;;
    worker) CI_TAG="worker-$RUN" "$C/worker.sh" ;;
    plan-db) CI_TAG="plan-$RUN" "$C/plan-db-tests.sh" ;;
    submissions-db) CI_TAG="sub-$RUN" "$C/submissions-db-tests.sh" ;;
    chat-db) CI_TAG="chat-$RUN" "$C/chat-db-tests.sh" ;;
    egress) CI_TAG="egress-$RUN" "$C/egress.sh" ;;
    records) CI_TAG="records-$RUN" "$C/records.sh" ;;
    zillow) CI_TAG="zillow-$RUN" "$C/zillow.sh" ;;
    overture-places) CI_TAG="overture-$RUN" "$C/overture-places.sh" ;;
    osm-places) CI_TAG="osm-places-$RUN" "$C/osm-places.sh" ;;
    place-status) CI_TAG="place-status-$RUN" "$C/place-status.sh" ;;
    parcel-points) CI_TAG="parcel-points-$RUN" "$C/parcel-points.sh" ;;
    clusters) CI_TAG="clusters-$RUN" "$C/clusters.sh" ;;
    events) CI_TAG="events-$RUN" "$C/events.sh" ;;
    news) CI_TAG="news-$RUN" "$C/news.sh" ;;
    migrations)
      CI_TAG="selftest-$RUN" "$C/migrations.sh" --self-test &&
        CI_TAG="main-$RUN" "$C/migrations.sh" &&
        CI_TAG="p0-05-$RUN" scout/db/tests/p0_05_legacy_import_test.sh
      ;;
    secrets) "$C/gitleaks.sh" ;;
    audit) "$C/audit.sh" ;;
    no-browser-source) "$C/shellcheck.sh" && "$C/no-browser.sh" source ;;
    ops) CI_TAG="ops-$RUN" "$C/ops.sh" ;;
    mail) CI_TAG="mail-$RUN" "$C/mail.sh" ;;
    mail-api)
      docker build -q --target app -t "$MAIL_API_IMAGE" scout >/dev/null &&
        CI_TAG="mail-api-$RUN" "$C/mail-api-live.sh"
      ;;
    mail-ingest)
      CI_TAG="m3-$RUN" "$C/mail-ingest.sh" &&
        CI_TAG="m9-$RUN" "$C/mail-alerts.sh" &&
        docker build -q --target app -t "$MAIL_INGEST_IMAGE" scout >/dev/null &&
        CI_TAG="m3-live-$RUN" "$C/mail-ingest-live.sh"
      ;;
    *) return 2 ;;
  esac
}

# one_job JOB: run one job in its own clone and write <JOB>.result with "pass" or "FAIL (exit N)".
one_job() {
  local j="$1" dir rc=0 start=$SECONDS
  if ((PAR > 1)); then
    dir="$WORK_BASE/$j"
    rm -rf "$dir"
    git clone -q --local --no-checkout "$REPO_DIR" "$dir" && git -C "$dir" checkout -q --detach "$FULL_SHA"
  else
    dir="$REPO_DIR"
  fi
  : >"$LOGS/$j.log"
  local attempt
  for attempt in 1 2; do
    rc=0
    (
      cd "$dir"
      # The browser tests time out when other jobs use the CPU. So the tests of web-e2e take the lock
      # E2E_LOCK exclusive (run_job): they wait until no job of any slot runs, and no job starts while they run.
      # Each other job waits at E2E_GATE, then takes E2E_LOCK shared. The compose jobs also take COMPOSE_LOCK.
      lock=()
      if [[ $j != web-e2e ]]; then
        flock -s "$E2E_GATE" true
        lock=(flock -s "$E2E_LOCK")
        [[ $COMPOSE_JOBS == *" $j "* ]] && lock+=(flock "$COMPOSE_LOCK")
      fi
      # shellcheck disable=SC2016 # The child shell expands $1.
      "${lock[@]}" timeout --kill-after=60s "${CI_JOB_TIMEOUT:-45m}" bash -c 'set -euo pipefail; run_job "$1"' _ "$j"
    ) >>"$LOGS/$j.log" 2>&1 || rc=$?
    # A host port can be in use for a short time by another program (an outgoing connection).
    # Then "docker run" stops at once with "failed to bind". Run the job one more time.
    if ((rc != 0 && attempt == 1)) && grep -q 'failed to bind\|address already in use' "$LOGS/$j.log"; then
      echo "[ci] The job could not bind a host port. Run it again." >>"$LOGS/$j.log"
      # Remove the containers of this run that "docker run" made but could not start.
      docker ps -aq --filter "name=$RUN" --filter status=created | xargs -r docker rm -f -v >/dev/null 2>&1 || true
      sleep 5
      continue
    fi
    break
  done
  ((PAR > 1)) && rm -rf "$dir"
  local result=pass
  ((rc == 0)) || result="FAIL (exit $rc)"
  printf '%-18s %-14s %4ss\n' "$j" "$result" "$((SECONDS - start))" | tee "$LOGS/$j.result"
}

if [[ ${1:-} == --list ]]; then
  printf '%s\n' "${ALL_JOBS[@]}"
  exit 0
fi
for j in "$@"; do
  [[ " ${ALL_JOBS[*]} " == *" $j "* ]] || fail "Unknown job $j. Use --list."
done
# Run the jobs in the order of ALL_JOBS (longest first), also when the arguments have a different order.
jobs=()
for j in "${ALL_JOBS[@]}"; do
  if [[ $# -eq 0 || " $* " == *" $j "* ]]; then jobs+=("$j"); fi
done
if ((PAR > 1)) && [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
  fail "The checkout has changes. Commit them, or use CI_PARALLEL=1."
fi

FULL_SHA="$(git rev-parse HEAD)"
WORK_BASE="$(mktemp -d "${TMPDIR:-/tmp}/scout-ci-$sha.XXXXXX")"
trap 'rm -rf "$WORK_BASE"' EXIT
mkdir -p "$LOGS"
rm -f "$LOGS"/*.result
export C RUN PAR LOGS WORK_BASE FULL_SHA REPO_DIR COMPOSE_JOBS COMPOSE_LOCK E2E_LOCK E2E_GATE E2E_WORKERS
export -f run_job one_job log fail

log "Commit $sha. ${#jobs[@]} jobs, $PAR at a time. Logs: $LOGS"
start=$SECONDS
# shellcheck disable=SC2016 # The child shell expands $1.
printf '%s\n' "${jobs[@]}" | xargs -P "$PAR" -I{} bash -c 'one_job "$1"' _ {} || true

# The summary keeps the job order of the list.
summary="$LOGS/summary.txt"
: >"$summary"
passed=0
failed=()
for j in "${jobs[@]}"; do
  if [[ -s $LOGS/$j.result ]]; then
    cat "$LOGS/$j.result" >>"$summary"
    grep -q ' pass ' "$LOGS/$j.result" && passed=$((passed + 1)) || failed+=("$j")
  else
    printf '%-18s %-14s\n' "$j" "FAIL (no result)" >>"$summary"
    failed+=("$j")
  fi
done
log "Time: $(((SECONDS - start) / 60)) min." | tee -a "$summary"
if ((${#failed[@]})); then
  log "$passed of ${#jobs[@]} jobs passed. Failed: ${failed[*]}" | tee -a "$summary"
  exit 1
fi
log "All ${#jobs[@]} jobs passed." | tee -a "$summary"
