# Scout — prototype foundation

First runnable slice of the system in the build brief: the **server/infrastructure
foundation** plus the **Android leg-relay + Android Auto advance-notification**
scaffold. This is Phase 1 + the navigation engine — not the whole system yet
(scraper, CAPTCHA relay, n8n flows, events, iOS come next).

## What's here

```
scout/
├── docker-compose.yml        # postgres+postgis, backend, n8n, ntfy
├── .env.example
├── db/
│   ├── schema.sql            # PostGIS schema (listings, snapshots, campgrounds, events, jobs)
│   └── seed.py               # sample listings along the Nampa→Boise corridor
├── backend/                  # FastAPI
│   └── app/
│       ├── optimization.py   # ROUTE BRAIN: corridor + ordered stop selection (unit-tested)
│       ├── routers/
│       │   ├── listings.py   # GET /listings/near        (PostGIS nearest-first)
│       │   ├── routing.py    # POST /route/most-houses    (Valhalla-style master itinerary)
│       │   └── activity.py   # WS /ws/activity, POST /relay/arrived, /notify/test-advance
│       ├── models.py · db.py · config.py · main.py
│       └── tests/test_optimization.py
└── android/                  # Kotlin scaffold (open in Android Studio)
    └── src/main/java/com/scout/nav/
        ├── MapNavProvider.kt     # provider abstraction (swap Google → MapLibre+Valhalla)
        ├── GoogleNavProvider.kt  # adapter stub
        ├── NavHandoff.kt         # google.navigation: per-leg handoff
        ├── LegRelayService.kt    # foreground GPS service: arrival detection + advance
        ├── CarAdvanceNotifier.kt # ← BASIC ANDROID AUTO ADVANCE NOTIFICATION
        └── BackendClient.kt      # REST + websocket to backend over Tailscale
```

## Run the server (Unraid or locally)

```bash
cp .env.example .env          # set a real SCOUT_PG_PASSWORD
docker compose up -d          # postgres+postgis, backend, n8n, ntfy
python db/seed.py             # optional: sample listings (set SCOUT_PG_HOST=localhost first)
curl localhost:8000/health
```

Key endpoints (expose `backend` on your tailnet; the phone app hits it over Tailscale):

| Method | Path | Purpose |
|---|---|---|
| GET  | `/listings/near?lat&lng&radius_m&min_beds&open_house_only` | nearest matching houses (map/list) |
| POST | `/route/most-houses` | build the optimized many-stop itinerary |
| POST | `/relay/arrived` | report arrival → returns next stop (drives the AA advance notification) |
| POST | `/notify/test-advance` | fire a synthetic advance event to test the AA notification |
| WS   | `/ws/activity` | live activity + advance stream |

Push goes out over **ntfy** (`scout-advance` topic) so the phone can raise the
Android Auto notification without Google FCM.

## What's verified vs. stubbed

**Verified here (ran against real Postgres+PostGIS):**
- Optimizer: corridor filtering, forward-progress ordering, score weighting, max-stops, wander, relay walk (6 unit tests pass).
- `/listings/near` returns nearest-first 3+ bed open houses with PostGIS distances.
- `/route/most-houses`: relay mode returns the full itinerary (e.g. 13 stops); handoff mode caps at 9.
- `/relay/arrived`: full advance loop walks every stop and signals the final destination.
- Backend boots degraded without a DB; Compose config validates.

**Stubbed / needs your environment:**
- Android code is source you compile in Android Studio (no Kotlin build here). The
  `GoogleNavProvider` in-app nav methods are TODO pending the Nav SDK key.
- **The Android Auto advance notification must be tested on a real head unit** —
  how it renders while Maps is navigating is the known unknown (see brief).
- Scraper (Patchright + CAPTCHA relay), events-ingest, n8n flows, geocoding of
  listing lat/lng, and the iOS app are later phases.

## Next phases (from the build brief)
2. Campgrounds via API (recreation.gov; then Idaho) + diff + notify
3. Real-estate scraper + CAPTCHA relay
4. Android phone UI (split map/list) + Google Nav SDK wiring
5. Events + AI suggestions
6. History/trends
7. iOS + CarPlay (contingent)
