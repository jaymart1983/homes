#!/usr/bin/env bash
# Mac check of the Swift skeleton (OPT-DRIVE). It needs swiftc. It does not need Xcode.
# 1. Parse each Swift file.
# 2. Compile the fallback rules for macOS and run the parity check against the web rule values.
# The check cannot compile the plugin or the widget. They need the iOS SDK of Xcode.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

for f in "$here"/Shared/*.swift "$here"/App/*.swift "$here"/Widget/*.swift; do
  swiftc -parse "$f"
done
echo "[drive] Each Swift file parses."

# macOS has no ActivityKit. A copy of the attributes file with no ActivityKit is sufficient for the rules.
sed -e 's/^import ActivityKit$//' -e 's/: ActivityAttributes {/ {/' \
  "$here/Shared/ScoutDriveAttributes.swift" > "$work/Attributes.swift"
swiftc -swift-version 5 -o "$work/parity" \
  "$work/Attributes.swift" "$here/App/ScoutDriveRules.swift" "$here/App/ScoutNearClient.swift" \
  "$here/Tests/main.swift"
"$work/parity"
