#!/usr/bin/env bash
# Build the app image, run the E-3 image check and push the image to the Scout registry on Unraid.
# This replaces the GHCR job of GitHub CI (owner decision 2026-11-16).
#
# The registry (CNCF Distribution, scout/ops/registry/registry.sh) listens on 127.0.0.1:55500 on Unraid only.
# This script opens an SSH tunnel to it. Docker accepts plain HTTP for a 127.0.0.1 registry.
# The image name is the same on both ends, so Unraid pulls the same reference.
#
# Usage: scout/ops/ci/publish-image.sh   (from a clean checkout of a commit that passed local-ci.sh)
# Output: a line "Deploy with: /mnt/user/appdata/scout/ops/deploy.sh 127.0.0.1:55500/scout-app@sha256:<digest>"
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

REGISTRY="127.0.0.1:55500"
REPO_NAME="$REGISTRY/scout-app"
SSH_HOST="${SCOUT_SSH_HOST:-unraid}"

cd "$REPO_DIR"
[[ -z "$(git status --porcelain)" ]] || fail "The checkout has changes. Publish only a clean commit."
sha="$(git rev-parse HEAD)"

log "Build the app image for $sha."
docker build -q --target app -t scout-app:ci scout >/dev/null
"$SCOUT_DIR/ops/ci/no-browser.sh" image scout-app:ci

ctl="$(mktemp -u "${XDG_RUNTIME_DIR:-/tmp}/scout-reg-ssh.XXXXXX")"
ssh -o BatchMode=yes -o ExitOnForwardFailure=yes -M -S "$ctl" -f -N \
  -L "$REGISTRY:$REGISTRY" "$SSH_HOST" || fail "The SSH tunnel to $SSH_HOST did not open."
trap 'ssh -S "$ctl" -O exit "$SSH_HOST" >/dev/null 2>&1 || true' EXIT

docker tag scout-app:ci "$REPO_NAME:sha-$sha"
docker tag scout-app:ci "$REPO_NAME:main"
docker push -q "$REPO_NAME:sha-$sha" >/dev/null
docker push -q "$REPO_NAME:main" >/dev/null
# Ask the registry for the digest. With the containerd image store, "docker inspect" can show a different
# digest (the local index) than the one that the registry keeps.
accept="application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json"
accept+=", application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.docker.distribution.manifest.v2+json"
digest="$(curl -fsSI -H "Accept: $accept" "http://$REGISTRY/v2/scout-app/manifests/sha-$sha" |
  tr -d '\r' | sed -n 's/^[Dd]ocker-[Cc]ontent-[Dd]igest: //p')"
[[ $digest =~ ^sha256:[0-9a-f]{64}$ ]] || fail "The registry gave no digest for sha-$sha."
ref="$REPO_NAME@$digest"
log "Pushed $REPO_NAME:sha-$sha"
echo "Deploy with: /mnt/user/appdata/scout/ops/deploy.sh $ref"
