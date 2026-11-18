# Runbook: Google photos on the place card (provider `google-places`)

This runbook is for the owner and the lead. An agent does not run these steps.
Run each command on the Unraid server in the Scout folder, like `scout/ops/runbooks/worker.md`.

When a person opens a place card (grocery, school, park, gym, restaurant and so on), the card shows up to
5 Google photos with left and right arrows. Nothing loads for the map pins.

## What the package installs

- Migration `scout/db/migrations/1340_place_photos.sql`:
  - Provider row `google-places` (off after install). Hosts `places.googleapis.com` and
    `lh3` to `lh6.googleusercontent.com` (the image hosts of a photo).
  - Settings (the money guard, see below).
  - Tables `jobs.place_photo_match` (the Google place ID of a place), `jobs.place_photo_set` and
    `jobs.place_photo_image` (a hand-off from the worker to the app, 10 minutes at most) and
    `jobs.google_places_usage` (the call counter).
- Worker tasks `scout:place_photos.search` and `scout:place_photos.image` (queue `interactive`).
- API routes `/api/places/{id}/photos...`. The app sends no outbound request. The images come from the app
  origin, so the CSP stays the E-7 policy and the browser sends no request to a Google host.

## Cost of one card

| Step | Google SKU | Free events each month | Scout cap (setting) |
|---|---|---|---|
| Open a card: 1 Text Search (name and a 150 m bias circle) | Text Search Pro | 5,000 | 40 a day, 4,500 a month |
| Show a photo: 1 media call | Place Photos | 1,000 | 40 a day, 900 a month |
| Get the image bytes from the photoUri | None | | |

- Photo 1 loads with the card. Each other photo loads only when the person moves to it.
- A place with no match (similar name, 200 m or nearer) gets no new search for 30 days. A match with no
  photo does the same. An error waits 1 day.
- At a cap the card shows no photo and no error. The count starts again on the next Pacific day or month.
- The code refuses a setting above 5,000 searches or 1,000 photos a month.

## Step 1: make the key (Google Cloud console)

1. Use the Google Cloud project with billing. Enable **Places API (New)** only. Do not enable the legacy
   Places API.
2. APIs & Services > Credentials > Create credentials > API key.
3. Edit the key:
   - Application restrictions: **IP addresses**. Add the public IP address of the server (or of the relay,
     when `SCOUT_EGRESS_RELAY=on`). Skip this restriction if the address changes.
   - API restrictions: **Restrict key**. Select **Places API (New)** only.
4. Copy the key. Do not paste it in a chat, a ticket or a file in the repository.

## Step 2: set the quotas (Google Cloud console)

The Scout caps are the first guard. The console quotas are the second guard.

1. APIs & Services > Places API (New) > Quotas & System Limits.
2. Lower each quota of the methods that Scout uses. Where the console has a "per day" quota, use it:
   - `SearchText` (Text Search): 150 a day, or 10 a minute when the console has no day quota.
   - `GetPhotoMedia` (Place Photos): 100 a day, or 10 a minute when the console has no day quota.
3. Set each other method (Place Details, Nearby Search, Autocomplete) to 0. Scout does not use them.
   Exception: the connector `google-place-ids` (runbook `optional-layers.md`) uses `SearchText` too.
4. Billing > Budgets & alerts: make a budget of 1 USD for the project with an email alert at 50 % and 100 %.

## Step 3: put the key in the secret file

The worker reads the key from the compose secret `google_places_key`
(`/run/secrets/google_places_key` in the container, `SCOUT_GOOGLE_PLACES_API_KEY_FILE`).

```sh
# On the server. The read prompt does not show the key. The file gets mode 400 and the worker uid.
read -rs KEY && printf '%s' "$KEY" > "$SCOUT_SECRETS_DIR/google_places_key" && unset KEY
chmod 400 "$SCOUT_SECRETS_DIR/google_places_key"
chown 10001:10001 "$SCOUT_SECRETS_DIR/google_places_key"
```

- `deploy.sh` makes an empty file when the file is absent. An empty file means "no key": no photo, no error.
- Restart the worker after a change of the file: `./dc.sh up -d --force-recreate worker`.
- The same file is the key of the connector `google-place-ids`. That connector has its own switch.

## Step 4: turn on the provider

1. The global pause must be off (`egress.global_pause`, see `worker.md`).
2. Jobs page (More > Jobs): turn on the provider `google-places`.
3. Open a place card on the map. The photo shows after 1 to 3 seconds.

Helper for the checks:

```sh
q() { ./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c "$1"; }
q "SELECT day, kind, calls FROM jobs.google_places_usage ORDER BY day DESC, kind LIMIT 10"
q "SELECT outcome, count(*) FROM jobs.place_photo_match GROUP BY outcome"
q "SELECT host, outcome, count(*) FROM jobs.request_log WHERE provider_key = 'google-places'
     AND at > now() - interval '1 day' GROUP BY 1, 2"
```

To change a cap (example: 20 photos a day):

```sh
q "UPDATE ops.setting SET value = '20'::jsonb, updated_at = now(), updated_by = 'owner'
    WHERE key = 'google_places.photo_daily_cap'"
```

Setting keys: `google_places.search_daily_cap`, `google_places.search_monthly_cap`,
`google_places.photo_daily_cap`, `google_places.photo_monthly_cap`. A value of 0 stops that call.

To turn the photos off: turn off `google-places` on the Jobs page. The cards then show no photo.

## When something is wrong

- No photo on any card: check the provider switch, the global pause, the key file (not empty) and
  `jobs.google_places_usage` (a cap). The worker log names the cause in one line with no key and no URL.
- `jobs.place_photo_match` has many `error` rows: the key or its API restriction is wrong (HTTP 403).
- The worker turned off the provider and wrote an alert "Provider google-places is disabled": a Google answer
  had a field outside the field mask. Open the billing report before you turn it on again.

## Google terms

- Scout stores only the Google place ID with no time limit (`jobs.place_photo_match`).
- Photo names, author names and image bytes stay in the hand-off rows for 10 minutes at most. The worker
  deletes each expired row. The browser keeps an image for 10 minutes at most (`max-age=600`).
- The card shows the author of each photo with its link and the text "Google Maps".
- Open point for the owner: the Google Maps Platform terms limit the display of Places content next to a
  map that is not a Google map. The Scout map is MapLibre. Read the current Places API policies before
  you turn on the provider.
