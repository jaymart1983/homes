# Cloudflare Tunnel for Scout v2

This file records the Tunnel settings in the repository (proposal-data-first.md 1.4 item 6). The dashboard holds the live settings. Change this file when you change the dashboard.

The owner does each step. An agent does not open the dashboard and does not hold the token.

## 1. Design

- The `cloudflared` connector runs inside the `app` container (PLAN.md section 3.1). `scout/ops/app-entry.sh` starts it with `--no-autoupdate`.
- `cloudflared` reaches Uvicorn at `http://localhost:8000` inside the same container. Uvicorn listens on `127.0.0.1` only. No other container and no host port can reach it.
- The Tunnel is remotely managed. The dashboard holds the public hostnames. The container holds only the token.
- `cloudflared` gets the variables `TUNNEL_TOKEN` and `PATH` only. It does not get a database password or an app key.
- The connector version changes only with a new app image. Dependabot proposes the new `cloudflare/cloudflared` digest in `scout/Dockerfile`.
- The router needs no open port. `cloudflared` opens outbound connections on port 7844 only.

## 2. Public hostnames

| Public hostname | Path | Service | Purpose |
|---|---|---|---|
| `app.scoutguide.net` | (all) | `http://localhost:8000` | Web app, REST API, MCP, OAuth |
| `content.scoutguide.net` | (all) | `http://localhost:8000` | Attachment content (`/content/*`) |
| (catch-all) | | `http_status:404` | Each other name gets 404 |

Do not add another hostname. Do not add a hostname that points to the Unraid host address, to Plex or to another service.

## 3. Make the new Tunnel (owner action 0.14)

The old Tunnel token is in the git history. Thus the old Tunnel must go.

1. Open the Cloudflare dashboard. Go to Zero Trust, then Networks, then Tunnels.
2. Select "Create a tunnel". Select the type "Cloudflared".
3. Type the name `scout-v2`. Select "Save tunnel".
4. On the page "Install and run a connector", find the token in the command for Docker. The token is the long text after `--token`.
5. On the Unraid host, open `/mnt/user/appdata/scout/env/app.env` with `nano`. Write the token after `TUNNEL_TOKEN=`. Save the file.
6. Do not paste the token in a chat, a ticket, a commit or a note.
7. In the dashboard, go to the tab "Public Hostname". Add the two hostnames of section 2. For each one, set the type `HTTP` and the URL `localhost:8000`.
8. Run the deploy (`scout/ops/runbooks/deploy.md`). The Tunnel page then shows the status "Healthy".
9. Open the old Tunnel in the list. Select "Delete". This step makes the old token not valid.
10. Go to DNS, then Records. Make sure that `app` and `content` are `CNAME` records to `<new tunnel id>.cfargotunnel.com`.
11. Make sure that no `A` or `AAAA` record points to the home address.

## 4. Checks

1. In the Tunnel list, `scout-v2` shows "Healthy".
2. On the Unraid host, run this command:

   ```
   /mnt/user/appdata/scout/ops/dc.sh logs app | grep -i "Registered tunnel connection"
   ```

   The output shows 4 lines (one for each connection).
3. On a phone with mobile data (not the home Wi-Fi), open `https://app.scoutguide.net/healthz`. The page shows `{"status":"ok"}`.
4. On the same phone, open `https://other.scoutguide.net/`. Cloudflare gives an error page, not the app.

## 5. Settings for later phases

- Before the OAuth tests (phase 2), check Bot Fight Mode and the AI agent policy of the zone (judge must_fix, cost-safety 16).
- An IP Access Allow rule applies to the full zone, not to one path.
- If the token leaks, make a new token in the Tunnel page ("Refresh token"), write it in `app.env`, and run `dc.sh up -d --force-recreate app`.
