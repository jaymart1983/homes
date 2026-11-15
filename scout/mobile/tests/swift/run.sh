#!/usr/bin/env bash
# Compile and run the Swift link policy tests. Xcode is not necessary.
#
# The script uses the first of these that is possible:
#   1. SCOUT_SWIFT_IMAGE is set and Docker works: run swiftc in that image. CI uses a pinned image
#      (scout/ops/ci/mobile.sh), so each CI run uses the same Swift version.
#   2. swiftc is installed (a Mac with the Command Line Tools): run it directly.
#   3. CI=true or SCOUT_SWIFT_REQUIRED=1: fail. A CI job must not pass without these tests.
#   4. A local run with no swiftc: print a note and exit with 0.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
mobile="$(cd "$here/../.." && pwd)"
policy="$mobile/ios/App/App/ScoutLinkPolicy.swift"

if [[ -n "${SCOUT_SWIFT_IMAGE:-}" ]] && command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  echo "[mobile] Swift link policy tests in $SCOUT_SWIFT_IMAGE"
  # The folder is read-only in the container. The container has no network.
  exec docker run --rm --network none -e SCOUT_SWIFT_REQUIRED=1 -v "$mobile:/src:ro" "$SCOUT_SWIFT_IMAGE" \
    bash /src/tests/swift/run.sh
fi
if ! command -v swiftc >/dev/null 2>&1; then
  if [[ "${CI:-}" == "true" || "${SCOUT_SWIFT_REQUIRED:-}" == "1" ]]; then
    echo "[mobile] FAILED: swiftc is not installed and no Swift image can run. The Swift link policy tests are necessary in CI." >&2
    exit 1
  fi
  echo "[mobile] swiftc is not installed. The Swift link policy tests did not run." >&2
  exit 0
fi
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
cp "$here/LinkPolicyMain.swift" "$work/main.swift"
swiftc -O -o "$work/link-policy-tests" "$policy" "$work/main.swift"
"$work/link-policy-tests"
