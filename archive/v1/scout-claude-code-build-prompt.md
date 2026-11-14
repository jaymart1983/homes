> **Replaced (2026-11-14).** This document belongs to the old Scout app (v1). It is archived and is not a build instruction. It names n8n, ntfy, Caddy and Tailscale-only access, which the rebuild removes. Use `docs/rebuild/PLAN.md`, `docs/rebuild/OWNER-DECISIONS.md` and the root `CLAUDE.md` instead.

# Scout — Build Prompt for Claude Code

You are helping me build **Scout**, a self-hosted personal system for scraping real-estate
listings, monitoring campground availability, and navigating to "drive past the most
matching houses" via a native mobile app with Android Auto. This prompt is the complete
spec and the source of truth for architecture decisions. A **verified Phase-1 prototype
already exists in this repo** — start from it, don't rebuild from scratch.

---

## 0. How I want you to work

- **Propose before building big.** At the start of each phase, lay out your plan (files,
  services, libraries, tradeoffs) and let me confirm before you write a lot of code.
- **Build phase by phase**, delivering something runnable at each step. Don't scaffold the
  whole system at once.
- **Run and verify** what you build. Stand up containers, hit endpoints, run tests. Show me
  output. Prefer "I ran it and here's the result" over "this should work."
- **Be honest about tradeoffs and dead ends.** I value "here's what won't work and why" over
  optimism. Flag fragile/anti-bot-sensitive areas explicitly.
- **Ask me at the decision points in §11** rather than guessing on things only I can answer
  (target sites, credentials, billing, hardware).
- Keep secrets in `.env` / a secrets manager, never committed.

---

## 1. What you're building

A personal, single-user system (not a product) that:

1. **Scrapes real-estate listings** (Zillow, Trulia, Homes.com — to confirm) twice daily,
   including photos, into a database with append-only history for price/status trend analysis.
2. **Monitors campground availability** (recreation.gov, Idaho State Parks) and notifies me
   when a previously-unavailable site/night opens up.
3. Provides a **Web UI** (activity dashboard, data browsing, and the CAPTCHA-solving surface).
4. Uses **n8n** for scheduling (with jitter) and left→right workflow automation.
5. Relays **CAPTCHA challenges to my phone** so I can solve them live when a scraper is blocked.
6. Has a **native mobile app** (Android first, iOS later) whose flagship feature plans a route
   that drives past the most matching for-sale houses between A and B, navigating on **Android
   Auto** (CarPlay is a contingent stretch goal).
7. Later: pull **events** (concerts/festivals) and use PostGIS to suggest campgrounds near them.

---

## 2. My environment

- **Server:** Unraid, ~4TB storage, Docker, **Tailscale** for private access. Located near
  Nampa/Boise, Idaho (use this for test data + geocoding defaults).
- **Phone:** Android, with an **Android Auto head unit** in the car for real testing.
- **iOS/Mac:** [CONFIRM] — needed only for the later iOS/CarPlay phase.
- The phone app reaches the backend **over Tailscale** (tailnet IP / MagicDNS), not the public
  internet. No Google FCM — push is self-hosted via **ntfy**.

---

## 3. Current state — the verified prototype (start here)

A runnable foundation is already in this repo and was verified against a real Postgres+PostGIS
instance. **Read it first and build on it.**

```
scout/
├── docker-compose.yml        # postgres+postgis, backend, n8n, ntfy
├── .env.example
├── db/
│   ├── schema.sql            # full PostGIS schema (see §7)
│   └── seed.py               # sample listings along the Nampa→Boise corridor
├── backend/                  # FastAPI (Python 3.12)
│   ├── Dockerfile · requirements.txt
│   └── app/
│       ├── optimization.py   # ROUTE BRAIN — corridor + forward-progress ordering
│       ├── routers/
│       │   ├── listings.py   # GET  /listings/near
│       │   ├── routing.py    # POST /route/most-houses  (+ in-memory itinerary store)
│       │   └── activity.py   # WS /ws/activity · POST /relay/arrived · POST /notify/test-advance
│       ├── models.py · db.py · config.py · main.py
│       └── tests/test_optimization.py     # 6 tests, all passing
└── android/                  # Kotlin scaffold (open in Android Studio; not yet compiled)
    ├── AndroidManifest.xml · app-build.gradle.kts · res/values/automotive_app_desc.xml
    └── src/main/java/com/scout/nav/
        ├── MapNavProvider.kt     # provider abstraction + GoogleNavProvider stub + (commented) MapLibre/Valhalla
        ├── NavHandoff.kt         # google.navigation: per-leg handoff intent
        ├── LegRelayService.kt    # foreground GPS service: arrival detection + advance state machine
        ├── CarAdvanceNotifier.kt # the basic Android Auto advance notification (CarAppExtender)
        ├── BackendClient.kt      # OkHttp REST + websocket to backend
        └── ItineraryModels.kt    # kotlinx.serialization models mirroring backend JSON
```

**Verified working (ran against live Postgres 16 + PostGIS 3.4):**
- Optimizer unit tests (6) pass: corridor filtering, forward-progress ordering, score
  weighting, max-stops cap, wander randomness, and the relay walk.
- `GET /listings/near` returns nearest-first matches with PostGIS geography distances.
- `POST /route/most-houses` returns the full itinerary in `relay` mode (uncapped) and caps at 9
  in `handoff` mode.
- `POST /relay/arrived` walks the whole itinerary stop-by-stop and reports the final destination.
- Backend boots in **degraded mode** without a DB (data endpoints return 503), and ntfy push
  fails gracefully.

**Stubbed / needs my environment:**
- Android is **source only** (no Kotlin compile happened). `GoogleNavProvider` nav methods are
  TODO pending a Google Maps Platform key with the Navigation SDK enabled.
- **The Android Auto advance notification has not been tested on a head unit** — that's the top
  thing to validate early (see §6).
- Scraper, CAPTCHA relay, events ingest, n8n flows, geocoding, Web UI, and iOS are not built yet.

Your first task: stand the prototype up (`docker compose up -d`, `python db/seed.py`, hit
`/health`, run the optimizer tests), confirm it works in my environment, then proceed to §9.

---

## 4. Hard architectural rules

1. **Two scraping problems, built differently.**
   - *Campgrounds = API-first.* recreation.gov has usable JSON APIs; the **camply** project
     (github.com/juftin/camply) already polls recreation.gov and notifies via ntfy — study or
     reuse it. **Idaho State Parks** runs a newer (2025) IDPR reservation system — inspect the
     site's XHR/network calls for JSON endpoints **before** resorting to browser automation.
     Browser fallback only when no API exists.
   - *Real estate = hard.* These sites are heavily anti-bot. Use a full stealth browser
     (below), expect to get challenged, and route CAPTCHAs to my phone.
2. **Stack:** PostgreSQL + **PostGIS** (geospatial + append-only history). Images stored on the
   filesystem (the 4TB mount), only paths/URLs in the DB. Scraper in **Python + Patchright**
   (default stealth driver; escalate to **Camoufox** if a site defeats it). Workflow engine
   **n8n**. Push via self-hosted **ntfy** (no Google FCM). Deploy via **Docker Compose**.
   Access over **Tailscale**.
3. **n8n owns orchestration, not scraping logic.** Pattern: n8n trigger (cron **+ jitter**) →
   calls the scraper service (HTTP) → scraper writes to the DB → n8n does the "right of the
   database" work (diffing, notifications, UI updates, AI calls). Keep heavy browser logic in
   the Python service, not in n8n nodes.
4. **History is append-only.** Never overwrite; insert snapshots (`listing_snapshots`,
   `availability_snapshots`) so next-season trend analysis is a simple query.
5. **Mobile:** Kotlin Multiplatform shared core + **native UI** (Compose / SwiftUI) + native car
   code. **Android first**, iOS later. CAPTCHA solving and notifications are **phone-only —
   never on the car surface.**
6. **In-app phone navigation** goes behind a `MapNavProvider` abstraction so Google can be
   swapped out. Default impl = **Google Navigation SDK** (free at personal volume); the
   escape hatch is a **MapLibre + self-hosted Valhalla** provider. Nothing else in the app
   changes when you switch providers.
7. **In-car navigation = hand off to the OS maps app.** Do **not** build a custom car nav
   surface. The leg-relay model (§5) is how many-stop routing reaches the car screen.

---

## 5. The navigation model — leg-relay (this is the core design)

The flagship "drive past the most houses" feature must work on the **Android Auto screen** with
**many stops**, beating the consumer Maps ~9–10 waypoint cap. The model:

- **Valhalla owns the full optimized many-stop itinerary** (uncapped), computed on the backend.
- **Google Maps navigates ONE leg at a time.** The app sends only the *next* destination via a
  `google.navigation:` intent; Maps drives that single leg (with its own rerouting) on the car
  screen.
- **The app advances on arrival.** A foreground location service detects arrival (geofence
  around the stop), reports it to the backend, gets the next stop, and prompts the next leg.
  Because each handoff is a single destination, **the ~9-stop cap never applies.**

**Advancing legs (respect Android's background-launch rules):**
- Android blocks background apps from launching activities, **but a launch from a notification's
  PendingIntent (system-sent) is allowed.** So on arrival, post a heads-up notification
  ("Arrived — navigate to next house?") whose tap fires the next leg. **One tap per stop,
  bulletproof.** This is what the prototype's `CarAdvanceNotifier` does (via `CarAppExtender` so
  it surfaces on Android Auto).
- For near-hands-free on my own device, `SYSTEM_ALERT_WINDOW` (overlay) permission grants
  background activity starts — **but overlays render on the phone screen, not the AA head unit**,
  and Android 15+ requires a visible overlay window. So on the car screen, advancing relies on a
  notification tap. **Do not rely on full-screen-intent auto-launch** — since Jan 2025 it's
  default-granted only to calling/alarm apps. Design for one tap/glance per leg; fully automatic
  fights the OS.

**Re-targeting ("I picked a different house"):** you can't command Maps to stop. Firing a new
`google.navigation:` intent **replaces** the current route — Maps switches to the new
destination. Since picking a house is a foreground tap, the launch is allowed; then have Valhalla
re-optimize the remaining sequence from the new stop.

**Valhalla's three roles:** (a) backend route **optimization** for most-houses, (b) the **master
itinerary** for the relay, (c) the self-hosted in-app nav **escape hatch** (MapLibre+Valhalla
`MapNavProvider`).

**Validate on real hardware early:** how the advance notification renders/behaves on the Android
Auto screen **while Maps is actively navigating** is the one genuine unknown. Prototype it on my
head unit before building more on top of it.

---

## 6. Android Auto realities (don't fight these)

- Custom car UI is **template-constrained**. A `PlaceListMapTemplate` (declare
  `androidx.car.app.category.POI`) can show nearby listings as a correlated map + numbered list,
  sideloadable via AA developer mode. That's the *optional* POI surface — separate from nav.
- You **cannot** overlay custom pins on Google Maps, **cannot** co-render your app beside Maps
  nav, and **cannot** officially mirror arbitrary UI to the head unit. Hacks (Screen2Auto/AAAD)
  are fragile/flagged/parked-only — not a foundation.
- Going through the Play Store doesn't unlock custom UI; a **closed/internal testing track**
  allows personal distribution without full production review.
- CAPTCHA, notifications detail, and WebViews are **phone-only, never on the car surface.**

---

## 7. Data model (already in `db/schema.sql`)

PostGIS, geography(Point,4326) so `ST_Distance` is meters and `<->` gives index-assisted
nearest-first. Tables:
- `listings` (geocoded `geom`, price/beds/baths/sqft, `is_open_house`, `thumbnail_url`, `details`
  jsonb) + GiST + filter indexes; `listing_snapshots` (append-only price/status history, html
  paths).
- `campgrounds`, `sites`, `availability_snapshots` (append-only, one row per site/night/scrape),
  `availability_changes` (derived unavailable→available transitions that drive notifications).
- `events` (geocoded, time-bounded, size estimate) for the later events phase.
- `scrape_jobs`, `job_runs` (job + run tracking, incl. a `captcha` status).

Extend as needed but keep the append-only history rule.

---

## 8. Component specs

- **Scraper service (Python + Patchright):** per-site adapters; writes listings + snapshots +
  downloads photos to the filesystem. Detects bot-walls/CAPTCHAs and triggers the relay. Honors
  per-site rate limits with jitter. Escalate to Camoufox for sites Patchright can't pass.
- **CAPTCHA relay:** when a scraper hits a challenge, surface the **live browser session to my
  phone** so I can solve it — e.g. a noVNC/remote-view of the headful browser exposed over
  Tailscale, with an ntfy push telling me to jump in. Pause the job until solved, then resume.
- **Campground monitoring:** poll APIs, snapshot availability, diff against the prior snapshot,
  write `availability_changes`, and push newly-available sites to ntfy (`scout-alerts`).
- **Backend API (FastAPI — exists):** `/listings/near`, `/route/most-houses`,
  `/relay/arrived`, `/notify/test-advance`, `/ws/activity`, `/health`. Add listing/campground
  browse + job-status endpoints as the Web UI needs them. Move the in-memory itinerary store to
  Postgres for persistence.
- **Web UI:** activity dashboard, data browse/search (map + table), and the CAPTCHA-solving view.
  Served over Tailscale.
- **n8n flows:** campground-availability (cron+jitter → poll → snapshot → diff → notify),
  new-listing-alert, update-ui. n8n connects to the same `postgres`.
- **Events (later):** Ticketmaster Discovery (free tier), SeatGeek, Eventbrite, PredictHQ
  (premium); PostGIS join events ↔ nearby campgrounds for AI suggestions.
- **Mobile app:** phone split map/list UI (read exact rotation — ROTATION_90 vs 270 — for the
  split layout), `MapNavProvider` (Google Nav SDK now), the leg-relay service + AA advance
  notification (exists), CAPTCHA WebView, ntfy-backed notifications.
- **iOS + CarPlay (contingent):** SwiftUI on the shared core; in-car nav = hand off to Apple/
  Google Maps via URL scheme (no entitlement needed). A custom CarPlay surface needs an
  Apple-granted entitlement (no sideload bypass, simulator-only until approved) — plan as if it
  won't be granted; treat it as upside.

---

## 9. Phased plan

1. **Foundation — mostly done.** Verify the prototype in my environment (compose up, seed,
   health, tests). Then: move the itinerary store to Postgres, add Tailscale reachability notes,
   wire ntfy topics.
2. **Campgrounds via API** (highest reliability, fastest win): recreation.gov polling →
   snapshots → diffs → n8n notify flow → basic Web UI activity/data view. Add Idaho once its XHR
   endpoints are mapped.
3. **Real-estate scraper + CAPTCHA relay:** one site end-to-end first (listings + photos +
   snapshots), then the live-view CAPTCHA relay to my phone, then add sites.
4. **Phone app UI + nav:** Compose split map/list, wire the Google Nav SDK into
   `GoogleNavProvider`, integrate the existing leg-relay + AA advance notification, and test the
   relay on the real head unit.
5. **Events + AI suggestions.**
6. **History/trends** views over the append-only snapshots.
7. **iOS + CarPlay** (contingent on §11 + Apple).

---

## 10. Decisions already made (don't re-litigate unless I raise it)

PostGIS over plain Postgres; images on filesystem; Patchright default + Camoufox escalation; n8n
over Node-RED; ntfy over FCM; Docker Compose over a VM; KMP shared core + native UI; Android
before iOS; CAPTCHA/notifications phone-only; Google Nav SDK behind a swappable `MapNavProvider`;
**leg-relay** for many-stop car nav; handoff to OS maps for in-car nav; CarPlay is a contingent
stretch goal only.

---

## 11. Confirm with me before coding these

1. **Real-estate target sites** and whether you should **log in** (changes anti-bot strategy and
   legality posture). Default assumption: Zillow + one other, no login.
2. **Idaho State Parks** — help me capture the IDPR site's XHR JSON endpoints before writing that
   adapter.
3. **Which event API** to start with (Ticketmaster free tier is the default).
4. **Geocoding source** for listing lat/lng (Nominatim self-hosted? Google? Census for US?).
5. **KMP shared core vs. Android-native-only** for now — KMP adds setup cost; confirm it's worth
   it before iOS exists.
6. **Google Maps Platform billing/API key** with Navigation SDK enabled (needed for in-app nav).
7. **Whether to attempt the CarPlay entitlement** at all, and **iOS dev machine** availability.
8. Anything touching **my accounts/credentials, payments, or irreversible actions** — surface it
   and let me do it; don't enter credentials yourself.

---

## 12. Hard-won implementation notes (avoid these traps)

- **Optimizer ordering:** order stops by their **projection along the origin→destination line**
  (forward progress), not by greedy-nearest insertion — greedy backtracks (picks a house near the
  destination first, then doubles back). The prototype already does projection-ordering; keep it.
- **Geo column:** `geography(Point,4326)` for meter distances + the `<->` KNN operator; GiST
  index it.
- **Backend resilience:** keep the "boot degraded without DB" behavior and best-effort
  (never-fatal) ntfy pushes.
- **AA advance notification:** `CarAppExtender` + `CarPendingIntent`; advance via a
  **notification-tap PendingIntent** (an allowed background activity start). Don't rely on
  full-screen-intent (gated to call/alarm apps since Jan 2025). `SYSTEM_ALERT_WINDOW` gives
  background-launch but is phone-screen only (not the head unit) and needs a visible overlay on
  Android 15+.
- **Can't stop Maps** programmatically — a new `google.navigation:` intent **replaces** the
  current route; that's the re-targeting mechanism.
- **Foreground service + "Allow all the time" location** is required so arrival detection keeps
  working while Maps is the foreground/car app. `foregroundServiceType="location"`.

---

## 13. Key external tools / references

- **camply** — github.com/juftin/camply (recreation.gov polling + ntfy; reuse/study for campgrounds)
- **Patchright** / **Camoufox** — stealth browser automation (real estate)
- **Valhalla** — self-hosted routing/optimization (master itinerary + nav escape hatch)
- **ntfy** — self-hosted push (no FCM)
- **Google Navigation SDK for Android** — in-app phone turn-by-turn (free ~1,000 dest/month)
- **androidx.car.app** (`app`, `app-projected`) — Android Auto notifications + templates
- **n8n** — workflow automation

Begin by confirming the prototype runs in my environment, then propose your plan for Phase 2.
