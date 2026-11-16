#!/bin/bash
# Start the Scout image registry on Unraid (owner decision 2026-11-16: no GHCR).
# Run on Unraid as root: ssh unraid bash -s < scout/ops/registry/registry.sh
#
# The registry is CNCF Distribution (open source, Apache 2.0). It listens on 127.0.0.1:55500 only.
# No other computer can reach it. The build machine pushes through an SSH tunnel (scout/ops/ci/publish-image.sh).
# deploy.sh pulls 127.0.0.1:55500/scout-app@sha256:<digest> on Unraid. Docker accepts plain HTTP for 127.0.0.1.
set -euo pipefail

# registry 3.0.0, image built 2026-01-28. More than 7 days old on 2026-11-16. Change the pin only with a new date check.
IMAGE="registry:3.0.0@sha256:6c5666b861f3505b116bb9aa9b25175e71210414bd010d92035ff64018f9457e"
NAME=scout-registry
DATA=/mnt/user/appdata/scout-registry

mkdir -p "$DATA"
chmod 700 "$DATA"
if docker inspect "$NAME" >/dev/null 2>&1; then
  have="$(docker inspect -f '{{.Config.Image}}' "$NAME")"
  if [[ $have == "$IMAGE" ]]; then
    docker start "$NAME" >/dev/null
    echo "The registry is up (no change)."
    exit 0
  fi
  echo "Replace the registry container. The images stay in $DATA."
  docker rm -f "$NAME" >/dev/null
fi
docker run -d --name "$NAME" --restart unless-stopped \
  -p 127.0.0.1:55500:5000 \
  -v "$DATA:/var/lib/registry" \
  -e REGISTRY_STORAGE_DELETE_ENABLED=true \
  -e OTEL_TRACES_EXPORTER=none \
  "$IMAGE" >/dev/null
for _ in $(seq 1 20); do
  if curl -fsS http://127.0.0.1:55500/v2/ >/dev/null 2>&1; then
    echo "The registry is up on 127.0.0.1:55500."
    exit 0
  fi
  sleep 1
done
echo "The registry did not answer on 127.0.0.1:55500." >&2
docker logs --tail 20 "$NAME" >&2
exit 1
