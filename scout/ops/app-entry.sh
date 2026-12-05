#!/usr/bin/env bash
# Start script of the app container (PLAN.md section 3.1).
#
# The script starts two processes:
#   1. Uvicorn with the FastAPI app on 127.0.0.1:8000. Only processes in this container can reach it.
#   2. cloudflared, the Cloudflare Tunnel connector, with --no-autoupdate and the token in TUNNEL_TOKEN.
# When one process stops, the script stops the other process and exits. Docker then applies the restart policy.
#
# Each process gets only the variables that it needs:
#   - Uvicorn does not get TUNNEL_TOKEN.
#   - cloudflared gets TUNNEL_TOKEN and PATH only. It does not get a database password or a key.
#
# SCOUT_TUNNEL=off starts Uvicorn only. Tests use this value. The production env file does not set it.
set -euo pipefail

log() { printf '[app-entry] %s\n' "$*" >&2; }

tunnel_token="${TUNNEL_TOKEN:-}"
unset TUNNEL_TOKEN TUNNEL_TOKEN_FILE
tunnel_mode="${SCOUT_TUNNEL:-on}"
unset SCOUT_TUNNEL

if [[ "$tunnel_mode" != "off" && -z "$tunnel_token" ]]; then
  log "TUNNEL_TOKEN is empty. Write the tunnel token in app.env (owner action 0.14). The app does not start."
  exit 64
fi

pids=()
stop_all() {
  local pid
  for pid in "${pids[@]}"; do
    kill -TERM "$pid" 2>/dev/null || true
  done
}
on_signal() {
  log "Received a stop signal. Stop all processes."
  stop_all
  wait || true
  exit 0
}
trap on_signal TERM INT

log "Start Uvicorn on 127.0.0.1:8000."
uvicorn scout.main:app \
  --host 127.0.0.1 --port 8000 \
  --proxy-headers --forwarded-allow-ips 127.0.0.1 \
  --no-server-header --timeout-graceful-shutdown 20 &
pids+=("$!")

if [[ "$tunnel_mode" != "off" ]]; then
  log "Start cloudflared with --no-autoupdate."
  env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp TUNNEL_TOKEN="$tunnel_token" \
    cloudflared tunnel --no-autoupdate --metrics 127.0.0.1:20241 run &
  pids+=("$!")
else
  log "SCOUT_TUNNEL=off. cloudflared does not start."
fi
unset tunnel_token

rc=0
wait -n "${pids[@]}" || rc=$?
log "A process stopped with exit code $rc. Stop the other processes. The container stops."
stop_all
wait || true
# A stop with code 0 is not expected. Exit with a code that is not 0, so the restart policy applies and the log shows it.
if [[ $rc -eq 0 ]]; then
  rc=70
fi
exit "$rc"
