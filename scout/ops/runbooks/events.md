# Runbook: event sources (work package EVT-01)

The worker reads events from two sources once each day:

- Ticketmaster Discovery API: concerts, sports and theatre for Salt Lake County with Lehi, and Ada County.
- NowPlayingUtah iCal feed: Utah community, arts and festival events. **Off** until the Utah Cultural Alliance answers.

Two more daily jobs support them:

- `events.geocode`: the Census geocoder gives a point for each new venue address, one time only (cache).
  It also decides again each `add_event` item of the review list that has an address and no point.
- `events.purge`: it deletes Ticketmaster content 30 days after the event end. It sends no request.
  It is **on** after install, also when the global pause is on.

Only events with a venue point inside a collection polygon (Salt Lake County, Lehi, Ada County) get a row.

| Provider | Host | Limit | After install |
|---|---|---|---|
| `ticketmaster` | `app.ticketmaster.com` | 120 requests each day (code limit) | Off |
| `nowplayingutah` | `nowplayingutah.com` | 2 requests each day | Off, with the reason "Off until the Utah Cultural Alliance gives permission" |
| `census-geocoder` | `geocoding.geo.census.gov` | 300 requests each day | Off |

A setting can make a limit lower. No setting can make a limit higher than the code limit.

## 1. Ticketmaster key (owner action 0.11)

1. Register at `https://developer.ticketmaster.com/` with your own account. Create an app. Copy the Consumer Key.
2. On the Unraid server, write the key to the secret file. Do not put the key in an env file.

   ```sh
   SECD=/mnt/user/appdata/scout/secrets
   install -m 400 /dev/null "$SECD/ticketmaster_key"
   # Paste the key with an editor, on one line, with no other text.
   nano "$SECD/ticketmaster_key"
   ```

3. Add the secret to the worker in `/mnt/user/appdata/scout/compose.yml` (or the compose file of your deploy):

   ```yaml
   services:
     worker:
       secrets:
         - realtyapi_key
         - anthropic_key
         - ticketmaster_key
   secrets:
     ticketmaster_key:
       file: ${SCOUT_SECRETS_DIR:-/mnt/user/appdata/scout/secrets}/ticketmaster_key
   ```

4. Restart the worker with the deploy script (`deploy.md`). The worker reads the key at the start of each run.
   It reads `/run/secrets/ticketmaster_key`. The variable `SCOUT_TICKETMASTER_KEY_FILE` can name another file.

## 2. Enable Ticketmaster and the geocoder

1. Deploy the release with the migration `0410_evt_01_events.sql`. Make sure that the area seed is loaded.
2. Open the Jobs page as the admin.
3. Enable the provider `census-geocoder`. Enable the schedule `events.geocode`.
4. Enable the provider `ticketmaster`. Do not raise the daily budget (120). Enable the schedule `events.ticketmaster`.
5. Start one run of `events.ticketmaster` by hand. Then start one run of `events.geocode`.

## 3. Check the first Ticketmaster run

1. On the Jobs page, the last run of the source `ticketmaster` must have the outcome `ok`.
   It must show 12 requests or a few more (2 areas, 6 month windows, more pages for a busy month).
2. In the explorer, count the events for each venue (the before-build check of `research/events.md`):

   ```sql
   SELECT p.name, count(*) FROM core.event e JOIN core.place p ON p.id = e.venue_place_id
    WHERE e.source_id = (SELECT id FROM core.source WHERE slug = 'ticketmaster')
    GROUP BY 1 ORDER BY 2 DESC;
   ```

   Expect venues such as Delta Center, Maverik Center, The Depot, Eccles Theater and Idaho Central Arena.
3. Check that no event is outside the collection areas:

   ```sql
   SELECT count(*) FROM core.event e
    WHERE NOT EXISTS (SELECT 1 FROM core.area a WHERE a.collect AND NOT a.is_rule_area
                       AND ST_Covers(a.geom, e.geom));
   ```

   The result must be 0.
4. Record the counts in `docs/rebuild/` (test record of phase 3).

## 4. NowPlayingUtah (only after the permission)

Do these steps only after the Utah Cultural Alliance gives permission in writing and names a client name.

1. Save the answer (email) with the project records.
2. In the explorer, as the admin, add the setting. Use the client name that the Alliance gave.
   Never use a browser name (for example "Mozilla" or "Safari"). The worker refuses such a name.

   ```sql
   INSERT INTO ops.setting (key, value, updated_by)
   VALUES ('events.nowplayingutah',
           '{"permission": "Utah Cultural Alliance email of <date>", "client_name": "<name from the Alliance>"}',
           'user:1');
   ```

3. Enable the provider `nowplayingutah` and the schedule `events.nowplayingutah`.
4. The first run stores only the events at addresses that the cache knows. The next `events.geocode` run
   geocodes the new addresses. The next feed run stores those events.
5. Check that a show in the two sources has one row:

   ```sql
   SELECT e.id, e.title, array_agg(DISTINCT s.slug) FROM core.event e
     JOIN raw.record r ON r.entity_type = 'event' AND r.entity_id = e.id
     JOIN core.source s ON s.id = r.source_id
    GROUP BY 1, 2 HAVING count(DISTINCT s.slug) > 1 LIMIT 20;
   ```

## When a run fails

- Outcome `blocked` after HTTP 403 or 429: the stop rule paused the provider for 24 hours. After 3 blocks in
  sequence the worker disables the provider and sends an alert. For NowPlayingUtah, a 403 can mean that the feed
  refuses the client name. Do not change the client name to a browser name. Write to the Alliance.
- Outcome `budget`: the provider reached its daily limit. The next daily run continues. Do not raise the limit.
- Outcome `error` with "Cannot read the Ticketmaster key file": do step 1 again.
- Outcome `error` with "HTTP 401": Ticketmaster refused the key. Check the key in the developer portal.
- Outcome `error` with "setting events.nowplayingutah": the permission note or the client name is missing.

## Terms and retention

- Ticketmaster permits storage only for reasonable periods. The source row `ticketmaster` has
  `storage_rule = 'expire'` and `retention_days = 30`. The job `events.purge` deletes each Ticketmaster event
  30 days after its end. For an event that NowPlayingUtah also gives, it removes the Ticketmaster links and image.
- Do not disable the schedule `events.purge` while Ticketmaster data exists.
- The source rows show the attribution: "Event data from Ticketmaster" and "Event data from NowPlayingUtah.com".
