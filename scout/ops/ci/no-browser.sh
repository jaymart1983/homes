#!/usr/bin/env bash
# E-3 no-browser check (PLAN.md section 6.3).
# No image may contain Chromium, Playwright, Patchright, Xvfb or noVNC.
#
# Usage:
#   no-browser.sh source        Scan the Dockerfiles and lock files. Runs on each push and pull request.
#   no-browser.sh image IMAGE   Scan the file list of a built image. Runs after the image build.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

PATTERN='chromium|chrome-headless|google-chrome|playwright|patchright|puppeteer|selenium|xvfb|novnc|websockify|x11vnc|geckodriver|chromedriver'

scan_source() {
  local files=() f hits
  while IFS= read -r f; do files+=("$f"); done < <(
    find "$SCOUT_DIR" \( -name node_modules -o -name .venv -o -name .svelte-kit -o -name fixtures \) -prune -o \
      -type f \( -name 'Dockerfile*' -o -name 'uv.lock' -o -name 'pyproject.toml' -o -name 'package.json' \
      -o -name 'package-lock.json' -o -name 'requirements*.txt' -o -name 'compose*.yml' \) -print | sort
  )
  [[ ${#files[@]} -gt 0 ]] || fail "No Dockerfile or lock file found under $SCOUT_DIR."
  if hits="$(grep -EinH "$PATTERN" "${files[@]}")"; then
    echo "$hits" >&2
    fail "E-3: a Dockerfile or lock file names a browser package."
  fi
  log "E-3 source scan passed on ${#files[@]} file(s)."
}

scan_image() {
  local image="$1" ctr hits
  ctr="$(docker create "$image")"
  # The file list of the image includes each layer result. No process starts.
  hits="$(docker export "$ctr" | tar -t | grep -Ei "$PATTERN" | head -20 || true)"
  docker rm "$ctr" >/dev/null
  if [[ -n "$hits" ]]; then
    echo "$hits" >&2
    fail "E-3: the image $image contains browser files."
  fi
  log "E-3 image scan passed on $image."
}

case "${1:-}" in
  source) scan_source ;;
  image) [[ -n "${2:-}" ]] || fail "Give the image name."; scan_image "$2" ;;
  *) fail "Usage: no-browser.sh source | no-browser.sh image IMAGE" ;;
esac
