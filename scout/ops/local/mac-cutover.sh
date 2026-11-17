#!/usr/bin/env bash
# shellcheck disable=SC2029 # The paths and values expand on the Mac on purpose.
# Move the live app from the Mac to Unraid (owner, 2026-11-16). Run on the Mac. It asks nothing.
#   1. Stop the Mac tunnel and the Mac app. app.scoutguide.net then shows an error until Unraid serves it.
#   2. Send the role list and a dump of the database scoutguide to Unraid over SSH.
#   3. Send the AI key store key (if the Mac has one) and the map tiles file (if the Mac has one).
# The database container pg-scout-local keeps running and keeps its data. Nothing on the Mac is deleted.
# Usage: bash mac-cutover.sh [ssh host of Unraid, default: unraid]
set -euo pipefail
HOST="${1:-unraid}"
DEST=/mnt/user/backups/scout/cutover
STATE="$HOME/.scout-local"

ssh -o BatchMode=yes "$HOST" "mkdir -p $DEST /mnt/user/appdata/scout/tiles && chmod 700 $DEST" ||
  { echo "SSH to $HOST failed. Give the host name: bash mac-cutover.sh <host>"; exit 1; }

# Check the database before the app stops, so that a wrong name stops nothing.
docker exec pg-scout-local psql -U scout -d scoutguide -Atc "select count(*) from core.listing" >/dev/null ||
  { echo "The Mac database scoutguide is not reachable. Nothing is stopped."; exit 1; }

echo "1. Stop the Mac tunnel and app."
docker stop scout-tunnel-local scout-app-local >/dev/null 2>&1 || true
docker update --restart=no scout-tunnel-local scout-app-local >/dev/null 2>&1 || true

echo "2. Send the roles and the database dump."
docker exec pg-scout-local pg_dumpall -U scout --globals-only | ssh "$HOST" "umask 077; cat > $DEST/globals.sql"
docker exec pg-scout-local pg_dump -U scout -d scoutguide -Fc | ssh "$HOST" "umask 077; cat > $DEST/scoutguide.dump"
local_sum="$(docker exec pg-scout-local sh -c 'pg_dump -U scout -d scoutguide --schema-only | wc -l')"
ssh "$HOST" "ls -l $DEST; echo schema lines on the Mac: $local_sum"

echo "3. Send the AI key store key and the map tiles."
if grep -q '^AI_KEY=.' "$STATE/secrets.env" 2>/dev/null; then
  grep -m1 '^AI_KEY=' "$STATE/secrets.env" | cut -d= -f2- | tr -d '\n' |
    ssh "$HOST" "umask 077; cat > /mnt/user/appdata/scout/secrets/ai_key_store_key"
  echo "AI key store key: sent"
else
  echo "AI key store key: the Mac has none"
fi
tiles="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/srv/tiles"}}{{.Source}}{{end}}{{end}}' scout-app-local 2>/dev/null || true)"
found="$(find "${tiles:-/nonexistent}" -maxdepth 1 -name "*.pmtiles" 2>/dev/null | head -1 || true)"
if [[ -n $found ]]; then
  echo "Map tiles: send $found"
  scp -q "$found" "$HOST:/mnt/user/appdata/scout/tiles/"
else
  echo "Map tiles: the Mac app has no .pmtiles file"
fi
echo "Done. Tell Claude: the Mac step is done."
