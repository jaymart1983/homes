#!/usr/bin/env bash
# Run all CI jobs on this computer (owner decision 2026-11-16: no paid GitHub CI).
# Each job calls the same scripts that .github/workflows/ci.yml called. The jobs run one after the other,
# because some jobs run "npm ci" or "uv sync" in the same folder.
#
# Usage: scout/ops/ci/local-ci.sh [--list] [JOB ...]
#   No JOB: run all jobs. --list: show the job names.
#   CI_LOG_DIR  Folder for the job logs. Default: ~/ci/logs/<short commit>.
#   CI_RUN_ID   Text for each CI_TAG. Default: <short commit>.
#   CI_JOB_TIMEOUT  Time limit for each job. Default: 45m.
# Exit code 0 means each job passed.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

cd "$REPO_DIR"
sha="$(git rev-parse --short=12 HEAD)"
RUN="${CI_RUN_ID:-$sha}"
LOGS="${CI_LOG_DIR:-$HOME/ci/logs/$sha}"
# The scripts use CI=true for the GitHub runner settings. SCOUT_LOCAL_CI marks this computer.
export CI=true SCOUT_LOCAL_CI=1

ALL_JOBS=(python agents-repo web img-proxy egress-relay mobile mail-edge web-e2e app-db worker plan-db
  submissions-db chat-db egress records zillow overture-places osm-places place-status parcel-points clusters
  events news migrations secrets audit no-browser-source ops mail mail-api mail-ingest)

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
      # and run run.sh without CI.
      pw="$(sed -n 's/^PW_VERSION="\([0-9.]*\)".*/\1/p' scout/web/e2e/run.sh)"
      (cd scout/web && npm ci --no-audit --no-fund) && (cd scout && uv sync --locked) &&
        (cd scout/web && npm install --prefix e2e --no-save --no-package-lock --no-audit --no-fund \
          "@playwright/test@$pw" && e2e/node_modules/.bin/playwright install --only-shell chromium) &&
        env -u CI scout/web/e2e/run.sh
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
      docker build -q --target app -t scout-app:m5a scout >/dev/null &&
        CI_TAG="mail-api-$RUN" "$C/mail-api-live.sh"
      ;;
    mail-ingest)
      CI_TAG="m3-$RUN" "$C/mail-ingest.sh" &&
        CI_TAG="m9-$RUN" "$C/mail-alerts.sh" &&
        docker build -q --target app -t scout-app:m3 scout >/dev/null &&
        CI_TAG="m3-live-$RUN" "$C/mail-ingest-live.sh"
      ;;
    *) return 2 ;;
  esac
}
export C RUN
export -f run_job log fail

if [[ ${1:-} == --list ]]; then
  printf '%s\n' "${ALL_JOBS[@]}"
  exit 0
fi
jobs=("$@")
[[ ${#jobs[@]} -gt 0 ]] || jobs=("${ALL_JOBS[@]}")

mkdir -p "$LOGS"
summary="$LOGS/summary.txt"
: >"$summary"
passed=0
failed=()
log "Commit $sha. ${#jobs[@]} jobs. Logs: $LOGS"
for j in "${jobs[@]}"; do
  start=$SECONDS
  # Each job runs in a subshell with the same time limit. "set -e" stays on inside the job.
  # shellcheck disable=SC2016 # The child shell expands $1.
  if timeout --kill-after=60s "${CI_JOB_TIMEOUT:-45m}" bash -c 'set -euo pipefail; run_job "$1"' _ "$j" \
    >"$LOGS/$j.log" 2>&1; then
    result=pass
    passed=$((passed + 1))
  else
    result="FAIL (exit $?)"
    failed+=("$j")
  fi
  printf '%-18s %-14s %4ss\n' "$j" "$result" "$((SECONDS - start))" | tee -a "$summary"
done

if ((${#failed[@]})); then
  log "$passed of ${#jobs[@]} jobs passed. Failed: ${failed[*]}" | tee -a "$summary"
  exit 1
fi
log "All ${#jobs[@]} jobs passed." | tee -a "$summary"
