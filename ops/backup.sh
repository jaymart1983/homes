#!/usr/bin/env bash
set -euo pipefail

APP="homes"
OPS_DIR="${HOMES_OPS_DIR:-/mnt/user/appdata/${APP}/ops}"
ENV_FILE="${HOMES_ENV_FILE:-/mnt/user/appdata/${APP}/env/${APP}.env}"
BACKUP_DIR="${HOMES_BACKUP_DIR:-/mnt/main/backups/${APP}}"

mkdir -p "${BACKUP_DIR}"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
OUT="${BACKUP_DIR}/${APP}-${TS}.sql.gz"

docker compose -f "${OPS_DIR}/compose.yml" --env-file "${ENV_FILE}" \
  exec -T db sh -c 'pg_dump -U "${POSTGRES_USER}" "${POSTGRES_DB}"' | gzip > "${OUT}"
chmod 600 "${OUT}"
find "${BACKUP_DIR}" -name "${APP}-*.sql.gz" -mtime +30 -delete
echo "[backup] wrote ${OUT}"
