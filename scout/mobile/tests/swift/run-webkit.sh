#!/usr/bin/env bash
# Test ScoutNavigationProxy.swift with a real WKWebView. This test runs only on a Mac with swiftc.
# It starts a local test server on 127.0.0.1. It sends no request to another host.
# Environment: MOBILE_TEST_PORT is the port of the test server (default 56101). The next port must be closed.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
app="$here/../../ios/App/App"
if [[ "$(uname -s)" != "Darwin" ]] || ! command -v swiftc >/dev/null 2>&1; then
  echo "[mobile] The WebKit test of the navigation proxy runs only on a Mac with swiftc. It did not run." >&2
  exit 0
fi
port="${MOBILE_TEST_PORT:-56101}"
work="$(mktemp -d)"
server_pid=""
cleanup() {
  [[ -n "$server_pid" ]] && kill "$server_pid" 2>/dev/null || true
  rm -rf "$work"
}
trap cleanup EXIT
cp "$here/NavigationProxyMain.swift" "$work/main.swift"
printf '<!doctype html><title>offline</title><p>Scout Guide cannot reach the server</p>\n' >"$work/offline.html"
swiftc -swift-version 5 -O -o "$work/navigation-proxy-tests" \
  "$app/ScoutLinkPolicy.swift" "$app/ScoutNavigationProxy.swift" "$work/main.swift"
python3 "$here/navigation_server.py" "$port" &
server_pid=$!
ready=0
for _ in $(seq 1 50); do
  if python3 -c "import socket,sys; s=socket.socket(); s.settimeout(0.2); sys.exit(s.connect_ex(('127.0.0.1', $port)))"; then
    ready=1
    break
  fi
  sleep 0.1
done
if [[ $ready -ne 1 ]]; then
  echo "[mobile] The local test server did not start on port $port." >&2
  exit 1
fi
"$work/navigation-proxy-tests" "http://127.0.0.1:$port" "http://127.0.0.1:$((port + 1))/ok" "file://$work/offline.html"
