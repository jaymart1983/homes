#!/usr/bin/env bash
set -euo pipefail

APP="homes"
OPS_DIR="${HOMES_OPS_DIR:-/mnt/user/appdata/${APP}/ops}"
ENV_FILE="${HOMES_ENV_FILE:-/mnt/user/appdata/${APP}/env/${APP}.env}"

if [[ -x "${OPS_DIR}/backup.sh" ]]; then
  "${OPS_DIR}/backup.sh"
fi

docker compose -f "${OPS_DIR}/compose.yml" --env-file "${ENV_FILE}" pull app cloudflared
docker compose -f "${OPS_DIR}/compose.yml" --env-file "${ENV_FILE}" --profile tools run --rm migrate
docker compose -f "${OPS_DIR}/compose.yml" --env-file "${ENV_FILE}" up -d db app cloudflared
echo "[deploy] ${APP} stack updated."
