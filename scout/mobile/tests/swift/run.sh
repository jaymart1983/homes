#!/usr/bin/env bash
# Compile and run the Swift link policy tests with swiftc. Xcode is not necessary. The Command Line Tools are enough.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
policy="$here/../../ios/App/App/ScoutLinkPolicy.swift"
if ! command -v swiftc >/dev/null 2>&1; then
  echo "[mobile] swiftc is not installed. The Swift link policy tests did not run." >&2
  exit 0
fi
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
cp "$here/LinkPolicyMain.swift" "$work/main.swift"
swiftc -O -o "$work/link-policy-tests" "$policy" "$work/main.swift"
"$work/link-policy-tests"
