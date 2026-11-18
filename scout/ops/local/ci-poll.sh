#!/usr/bin/env bash
# Local CI watcher for the Windows build machine (WSL). The systemd user timer scout-ci.timer runs it.
#
# Each run:
#   1. Fetch the GitHub repository into a mirror (~/ci/repo.git).
#   2. Find the commits to test: the heads of main, rebuild/integration and each open pull request.
#   3. Test each new commit with scout/ops/ci/local-ci.sh in a fresh clone. SLOTS commits run at the same time.
#      When a slot is free, the run fetches again and starts the next new commit. So a new pull request head
#      does not wait until all running commits end. The run stops when no commit runs and no new commit waits.
#   4. Send the result to GitHub as the commit status "local-ci" (free API). The pull request page shows it.
#      A head of main or rebuild/integration with the same tree as a passed commit passes at once.
#      state/trees.txt holds the tree of each passed commit.
#   5. After a pass on main, build the app image and push it to the Unraid registry (publish-image.sh).
#
# Usage: scout/ops/local/ci-poll.sh [--once SHA]
#   --once SHA  Test this commit now, also when it was tested before. Do not publish an image.
# The script reads no Bitwarden secret. gh.exe (the Windows GitHub CLI) gives the GitHub login.
set -euo pipefail

REPO="${SCOUT_CI_REPO:-jaymart1983/scout}"
BASE="${SCOUT_CI_HOME:-$HOME/ci}"
MIRROR="$BASE/repo.git"
DONE="$BASE/state/done.txt"
TREES="$BASE/state/trees.txt"
KEEP_LOGS=30
# Commits tested at the same time. Each one runs CI_PARALLEL jobs (local-ci.sh, default 3).
SLOTS="${SCOUT_CI_SLOTS:-2}"
GH="${SCOUT_CI_GH:-gh.exe}"

mkdir -p "$BASE/state" "$BASE/logs" "$BASE/work"
exec 9>"$BASE/state/lock"
flock -n 9 || { echo "[ci-poll] Another run is active. Stop."; exit 0; }
touch "$DONE" "$TREES"

# Remove CI containers and networks that a stopped run left, for example after a WSL restart.
# A leftover network with a fixed subnet stops the next compose job.
# The names come from the CI_TAG of local-ci.sh: <short commit>-s<slot>, "m1t..." (mail.sh), "scoutv2-..." (ops, worker).
# An agent can run local-ci.sh with its own slot at this time. Each job of local-ci.sh holds e2e.lock.
# So remove the names only when this script gets e2e.lock exclusive, that is when no job of any run is active.
CI_NAME='[0-9a-f]{12}-s[0-9]|^m1t|^scoutv2-|^net-'
(
  flock -n -x 8 || exit 0
  docker ps -a --format '{{.Names}}' | grep -E "$CI_NAME" | xargs -r docker rm -f -v >/dev/null 2>&1 || true
  docker network ls --format '{{.Name}}' | grep -E "$CI_NAME" | xargs -r docker network rm >/dev/null 2>&1 || true
) 8>"$BASE/state/e2e.lock"

say() { printf '[ci-poll] %s %s\n' "$(date '+%F %T')" "$*"; }

set_status() { # set_status SHA STATE DESCRIPTION
  "$GH" api -X POST "repos/$REPO/statuses/$1" -f state="$2" -f context=local-ci \
    -f description="$3" >/dev/null || say "Could not send the status $2 for $1."
}

# find_targets: fetch the repository and set the array "targets" to "SHA LABEL" lines.
find_targets() {
  if [[ -d $MIRROR ]]; then
    git --git-dir="$MIRROR" fetch -q --prune origin '+refs/heads/*:refs/heads/*' || say "The fetch failed."
  else
    git clone -q --mirror "https://github.com/$REPO.git" "$MIRROR"
  fi
  targets=()
  local b sha label prs
  for b in main rebuild/integration; do
    sha="$(git --git-dir="$MIRROR" rev-parse -q --verify "refs/heads/$b" || true)"
    [[ -n $sha ]] && targets+=("$sha $b")
  done
  prs="$("$GH" pr list -R "$REPO" --state open --json number,headRefOid \
    -q '.[] | "\(.headRefOid) pr-\(.number)"')" || { say "The pull request list failed."; return 0; }
  while read -r sha label; do
    [[ -n $sha ]] && targets+=("$sha $label")
  done <<<"$prs"
  return 0
}

if [[ ${1:-} == --once ]]; then
  [[ -n ${2:-} ]] || { echo "Give a commit SHA." >&2; exit 2; }
  find_targets
  targets=("$(git --git-dir="$MIRROR" rev-parse "$2^{commit}") once")
else
  find_targets
fi

# same_tree SHA: print the label of a passed commit with the same tree as SHA. Print nothing when there is none.
same_tree() {
  local tree
  tree="$(git --git-dir="$MIRROR" rev-parse "$1^{tree}")" || return 0
  awk -v t="$tree" '$1 == t { label = $2 } END { if (label != "") print label }' "$TREES"
}

# select_jobs SHA RUNNER: print the jobs for a pull request commit, from the files that it changes against
# rebuild/integration. Print "all" for a change that the rules do not cover. main and integration always run all.
DB_JOBS="python app-db worker plan-db submissions-db chat-db egress records zillow overture-places osm-places
  place-status parcel-points clusters events news migrations mail-ingest mail-api"
select_jobs() {
  local base files f jobs="secrets no-browser-source"
  base="$(git --git-dir="$MIRROR" merge-base refs/heads/rebuild/integration "$1")" || { echo all; return; }
  files="$(git --git-dir="$MIRROR" diff --name-only "$base" "$1")"
  while IFS= read -r f; do
    case "$f" in
      "") ;;
      docs/* | *.md | .github/*) ;;
      scout/ops/ci/lib.sh | scout/ops/ci/local-ci.sh | scout/Dockerfile | scout/pyproject.toml | scout/uv.lock)
        echo all; return ;;
      scout/scout/* | scout/tests/* | scout/db/* | scout/data/* | scout/contracts/*) jobs+=" $DB_JOBS" ;;
      scout/web/e2e/*) jobs+=" web-e2e" ;;
      scout/web/package.json | scout/web/package-lock.json) jobs+=" web web-e2e audit" ;;
      scout/web/*) jobs+=" web web-e2e" ;;
      scout/mobile/*) jobs+=" mobile" ;;
      scout/ops/cloudflare/img-proxy/*) jobs+=" img-proxy" ;;
      scout/ops/cloudflare/scout-egress/*) jobs+=" egress-relay" ;;
      scout/ops/cloudflare/mail-edge/*) jobs+=" mail-edge" ;;
      scout/ops/cloudflare/*) ;;
      scout-agents/*) jobs+=" agents-repo" ;;
      scout/ops/ci/pytest-shards.sh) jobs+=" python app-db egress records" ;;
      scout/ops/ci/*) jobs+=" $(basename "$f" .sh | sed 's/-tests$//; s/^gitleaks$/secrets/; s/^mail-api-live$/mail-api/; s/^mail-ingest-live$\|^mail-alerts$/mail-ingest/')" ;;
      scout/ops/local/* | scout/ops/registry/*) ;;
      scout/ops/*) jobs+=" ops mail worker" ;;
      *) echo all; return ;;
    esac
  done <<<"$files"
  # Keep the known job names only, each one time.
  tr -s ' \n' '\n' <<<"$jobs" | grep -xF -f <("$2" --list) | sort -u | tr '\n' ' '
}

# test_commit SHA LABEL SLOT: test one commit in its own clone. The slot gives its own ports (local-ci.sh).
test_commit() {
  local sha="$1" label="$2" slot="$3" short work logs runner start mins failed
  short="${sha:0:12}"
  work="$BASE/work/$short"
  logs="$BASE/logs/$short"
  say "Test $short ($label, slot $slot)."
  rm -rf "$work"
  # A full local clone, not a worktree: gitleaks needs the .git folder inside the mounted folder.
  git clone -q --no-checkout "$MIRROR" "$work"
  git -C "$work" checkout -q --detach "$sha"
  if [[ ! -f $work/scout/ops/ci/lib.sh ]]; then
    say "Skip $short ($label): the commit has no CI scripts (old app)."
    [[ $label == once ]] || echo "$sha" >>"$DONE"
    rm -rf "$work"
    return 0
  fi
  # A commit from before local-ci.sh uses the copy that ci-setup.sh installed. The job scripts come from the commit.
  runner="$work/scout/ops/ci/local-ci.sh"
  if [[ ! -f $runner ]] || ! grep -q CI_SLOT "$runner"; then
    install -m 755 "$BASE/bin/local-ci.sh" "$runner"
  fi
  set_status "$sha" pending "Local CI is running on the build machine."
  start=$SECONDS
  # A pull request runs only the jobs for its files. main and rebuild/integration run all jobs.
  local sel=() what="all local CI jobs"
  if [[ $label == pr-* ]]; then
    read -ra sel <<<"$(select_jobs "$sha" "$runner")"
    [[ ${sel[0]:-all} == all ]] && sel=() || what="the ${#sel[@]} selected jobs"
  fi
  say "$short ($label): ${what}${sel[*]:+ (${sel[*]})}."
  if CI_SLOT="$slot" CI_LOG_DIR="$logs" "$runner" "${sel[@]}" >"$logs.out" 2>&1; then
    mins=$(((SECONDS - start) / 60))
    set_status "$sha" success "Passed $what ($mins min)."
    say "Pass $short ($label, $mins min)."
    [[ $label == once ]] || echo "$(git -C "$work" rev-parse 'HEAD^{tree}') $label $sha" >>"$TREES"
    if [[ $label == main ]]; then
      if "$work/scout/ops/ci/publish-image.sh" >"$logs/publish.log" 2>&1; then
        say "Published: $(grep '^Deploy with:' "$logs/publish.log" || true)"
      else
        say "The image publish failed. Read $logs/publish.log."
      fi
    fi
  else
    failed="$(sed -n 's/^\[ci\] .* Failed: //p' "$logs/summary.txt" 2>/dev/null | head -1)"
    set_status "$sha" failure "Failed: ${failed:-see the log on the build machine}"
    say "FAIL $short ($label). Failed: ${failed:-unknown}. Logs: $logs"
  fi
  [[ $label == once ]] || echo "$sha" >>"$DONE"
  rm -rf "$work"
}

# Run up to SLOTS commits at the same time. Each running commit holds one slot.
# slot_pid[S] is the process of slot S. slot_sha[S] is its commit.
declare -A slot_pid=() slot_sha=()
free_slot() { # Set FREE to a free slot. Return 1 when all slots are busy.
  local s
  for ((s = 0; s < SLOTS; s++)); do
    if [[ -z ${slot_pid[$s]:-} ]] || ! kill -0 "${slot_pid[$s]}" 2>/dev/null; then
      slot_pid[$s]=""
      slot_sha[$s]=""
      FREE=$s
      return 0
    fi
  done
  return 1
}
busy_slots() { # Print the number of busy slots.
  local s n=0
  for ((s = 0; s < SLOTS; s++)); do
    [[ -n ${slot_pid[$s]:-} ]] && kill -0 "${slot_pid[$s]}" 2>/dev/null && n=$((n + 1))
  done
  echo "$n"
}
running() { # running SHA: return 0 when a slot tests SHA now.
  local s
  for ((s = 0; s < SLOTS; s++)); do
    [[ ${slot_sha[$s]:-} == "$1" ]] && kill -0 "${slot_pid[$s]:-0}" 2>/dev/null && return 0
  done
  return 1
}

# start_new: start each new target in a free slot. A head of main or integration with the tree of a passed
# commit gets its status at once.
start_new() {
  local t sha label other
  for t in "${targets[@]}"; do
    sha="${t%% *}"
    label="${t#* }"
    if [[ $label != once ]] && grep -qx "$sha" "$DONE"; then
      continue
    fi
    running "$sha" && continue
    if [[ $label == main || $label == rebuild/integration ]]; then
      other="$(same_tree "$sha")"
      if [[ -n $other ]]; then
        local desc="Same tree as ${other/#pr-/PR #}, which passed"
        [[ $other == pr-* ]] || desc="Same tree as $other, which passed"
        set_status "$sha" success "$desc"
        say "Pass ${sha:0:12} ($label): same tree as $other."
        echo "$sha" >>"$DONE"
        continue
      fi
    fi
    free_slot || return 0
    test_commit "$sha" "$label" "$FREE" &
    slot_pid[$FREE]=$!
    slot_sha[$FREE]=$sha
  done
}

start_new
if [[ ${1:-} != --once ]]; then
  # While a commit runs, look for new commits each REFRESH seconds and when a slot becomes free.
  REFRESH="${SCOUT_CI_REFRESH:-60}"
  last=$SECONDS
  while (($(busy_slots) > 0)); do
    before="$(busy_slots)"
    sleep 5
    if (($(busy_slots) < before || SECONDS - last >= REFRESH)); then
      find_targets
      start_new
      last=$SECONDS
    fi
  done
fi
wait

# Keep only the newest log folders.
find "$BASE/logs" -mindepth 1 -maxdepth 1 -type d -printf '%T@ %p\n' | sort -rn | tail -n +$((KEEP_LOGS + 1)) |
  cut -d' ' -f2- | while IFS= read -r d; do rm -rf "$d" "$d.out"; done
