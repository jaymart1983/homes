> **Replaced (2026-11-14).** This document belongs to the old Scout app (v1). It is archived and is not a build instruction. It names n8n, ntfy, Caddy and Tailscale-only access, which the rebuild removes. Use `docs/rebuild/PLAN.md`, `docs/rebuild/OWNER-DECISIONS.md` and the root `CLAUDE.md` instead.

# Scout overnight build — progress log
(Durable state for autonomous resume. Plan: ~/.claude/plans/synchronous-munching-feigenbaum.md)

## Baseline (2026-06-17 22:25)
- backend 200, scraper 200. Counts: listings 5396, campgrounds 3574, events 159,
  scrape_queue 974, notifications 40. pg_dump → /mnt/user/appdata/scout/backups/baseline_*.sql
- UI version before overnight: 2026.06.17.26

## Deploy/verify recipe
- Edit local → `node --check`/`py_compile` → scp /tmp → in-container `.bak` backup →
  `docker cp` → restart container if Python changed → run smoke + E2E → bump version.json.
- Smoke: scout/tools/smoke.sh (run on host). E2E+shots: scout/tools/e2e.py (docker exec scraper).
- Rollback: restore `<file>.bak` in container + restart.

## Phase status
- [x] Test harness + baseline (#12) — VERIFIED (smoke.sh + e2e.py work; can view shots)
- [~] A: redesign + SVG icons/logo (#13) — iter-1 VERIFIED & DEPLOYED (UI 2026.06.18.1):
      new design tokens/shadows/radius, Inter font, pill nav, soft-UI cards w/ hover,
      gradient bars, focus rings, SVG pin logo (replaced 🧭). smoke PASS, no JS errors.
      iter-2 TODO: bento-grid dashboard layout; emoji map markers/modal-fallbacks → SVG
      line icons; pricing heatmap toggle on map.
- [x] B: Locations page + remove RapidAPI (#14) — VERIFIED & DEPLOYED (UI 2026.06.18.2):
      007_locations migration + seed 10 cities; routers/locations.py CRUD + /locations/sync;
      scheduler.sync_locations() reconciles location_id-tagged jobs (10 locs × 4 = 40 jobs:
      realestate+events daily, campgrounds_osm bbox + campgrounds_rec weekly); called on
      CRUD + worker startup; geocodes locations missing lat/lng. Locations tab UI (autocomplete
      add + radius + source chips + Pause/Remove) — screenshot reviewed, looks great. RapidAPI
      removed (dropdown option + site==="api" branch). Create/update/delete→sync verified
      (add 1 / remove 1 round-trips). Removed 18 old loose recurring jobs. smoke PASS.
      NOTE backend /realestate/pull + REGISTRY left in place (dead, harmless) — optional later cleanup.
- [x] C: API key store (#15) — VERIFIED & DEPLOYED (UI 2026.06.18.3):
      008_secrets.sql; services/secrets.py (Fernet); routers/secrets.py write-only
      (GET names+set/unset, PUT, DELETE); Settings → Integrations panel (anthropic,
      census, walkscore, greatschools, nps, ticketmaster, seatgeek, shovels). Verified:
      set→set:true, value NEVER returned, DB stores ciphertext (gAAAA…), service decrypt
      round-trips, clear works. cryptography installed in container + added to requirements.txt.
      KEY PERSISTENCE: Fernet key at /app/secret.key inside scout-backend-1 (auto-generated,
      mode 600, OUTSIDE the DB). Survives `docker restart`. CAVEAT: a full image rebuild/
      recreate loses the key → stored secrets become undecryptable (user re-enters keys).
      To make durable across rebuilds later: mount a volume or set SCOUT_SECRET_KEY in compose.
- [x] D: Weather (Open-Meteo) (#16) — VERIFIED & DEPLOYED (UI 2026.06.18.4):
      services/weather.py (Open-Meteo, no key, 1h cache, WMO code→emoji); GET /weather?lat&lng
      in meta.py (graceful on error); dashboard weather strip (current + 5-day, uses home or
      first location, fallback Boise). Verified Boise forecast + strip screenshot looks great.
- [x] E: National events (Bandsintown + JSON-LD) (#17) — VERIFIED & DEPLOYED (scraper):
      events.py aggregator_urls now [allevents.in, bandsintown.com/c/<city>-<st>] — verified
      per-source counts (Boise: allevents 11, bandsintown 36; eventbrite+10times returned 0,
      dropped). Threaded lat/lng/radius through _h_events→/scrape_events→scrape (reserved).
      Per-source count logging added. Boise events job ingested +36, geocoded correctly
      (Treefort/Chelsea Handler etc). events 175→211. smoke PASS.
      NOTE: some aggregator cross-listings (e.g. Meridian MS) appear but geocode to their
      true location — minor noise, not mis-pinned.
- [x] F: AI weekend-planner + hotspots (#18) — VERIFIED & DEPLOYED (UI 2026.06.18.5):
      services/ai.py (Anthropic claude-sonnet-4-6 via secrets.get_secret('anthropic');
      gathers market_areas + value_listings(low $/sqft) + available_campgrounds + upcoming
      events + weather → strict-JSON hotspots + family trips); routers/ai.py POST /ai/suggest;
      Dashboard "💡 Scout AI" card (radius select + Get suggestions; no-key → prompts to add
      key in Settings). Verified no-key path graceful, card renders, smoke PASS.
      NEEDS USER: add Anthropic key to actually generate suggestions.
      permits.py (Census BPS) DEFERRED → folded into Phase J (assessor/permits focus).
- [x] G: proximity overlays (#19) — VERIFIED & DEPLOYED (UI 2026.06.18.6):
      services/area_context.py: flood (FEMA NFHL keyless), parks (OSM Overpass keyless —
      NOTE: Overpass 406s without a User-Agent header, fixed), walk (Walk Score key),
      schools (GreatSchools key). GET /context?lat&lng&address in meta.py (each field null
      if unavailable). Listing modal now appends an "Area" section (pullListingContext → d._area
      → renderListing). Verified: Boise/Kuna /context returns flood Zone X + 5-8 parks;
      modal Area section renders (screenshot). walk/schools graceful w/o keys. smoke PASS.
- [x] H: CAPTCHA campgrounds + approval gate (#20) — VERIFIED & DEPLOYED (UI 2026.06.18.7):
      scraper sites/idaho.py (ReserveAmerica, relay.wait_until_solved on captcha; safety guard
      returns [] for non-Idaho locations) + /scrape_campgrounds_captcha endpoint. scheduler:
      kind 'campgrounds_captcha' in OWN lane 'captcha'; APPROVAL GATE in _claim_due → flips
      to status='needs_approval' + notifies (category captcha_approval, link tab=queue), never
      auto-runs. POST /scrape/approve/{id} (→queued+approved+top priority). Queue UI shows an
      "Approve ▶" button on needs_approval rows (Scout.approveJob). VERIFIED end-to-end with a
      dummy: gate→needs_approval+notify, approve→ran→done safely (guard returned empty, no real
      captcha). smoke PASS.
      MORNING TASK: one real job is PARKED at needs_approval (location "Idaho State Parks").
      Tap Approve in Queue → it opens ReserveAmerica → solve the CAPTCHA via the noVNC surface
      (Queue tab bottom). The list-parsing step (campground rows→ingest) is a TODO to finish
      WITH you once we see the solved page. (campgrounds_captcha jobs are manual/enqueue for
      now — sync_locations does NOT create them.)
      Queue UI polish TODO: filter/auto-prune 'done' rows (list is long).
- [x] I: Auth (email+password+TOTP, flag-gated) (#21) — VERIFIED & DEPLOYED, FLAG OFF:
      deps pyotp/pyjwt/pwdlib[argon2] (+requirements); 009_users.sql; services/auth.py
      (Argon2 + JWT HS256 w/ /app/secret.key + helpers); routers/auth.py (/login, /me,
      /totp/enroll, /totp/verify, /logout); main.py auth-gate middleware enforced ONLY when
      SCOUT_AUTH_REQUIRED=true (default off → open, current behavior). Seeded user. Verified
      via curl: login→JWT, /me→ok, bad pw→401, enroll→otpauth uri; smoke PASS (open). Default
      password recorded above. Login PAGE deferred (needed before enabling the flag).
- [~] J: decision-engine pages (#22) — IN PROGRESS (UI 2026.06.18.8):
      [x] J0 feature flags: GET/PUT /features (app_settings 'features', defaults on);
          Settings→Features toggle panel; applyFeatures() hides nav+section when off;
          3 new tabs (Invest/Neighborhoods/Explore) added w/ placeholders. Verified — nav
          shows all three, Invest renders filter+placeholder, toggle hides tab.
      [x] J1 census: services/census.py (FCC point→tract works: Ada=16001; ACS needs a
          'census' key — keyless is gone). GET /demographics → graceful census_key_required.
      [x] J2 assessor.py + GET /assessor?lat&lng — VERIFIED & DEPLOYED (UI 2026.06.18.9):
          parcel/assessor at a point, best-effort, cached 1d, null on no-coverage/error.
          Token-free Meridian ArcGIS Server (gis.meridiancity.org CD/AGOL_Parcels) gives
          APN+situs address+ZONING+ACRES for Meridian (verified: R-8, 0.12ac). County-wide
          assessed-value/last-sale needs a token — the public Ada hub layer
          (services3.arcgis.com/hrGHbYKdjpN9Dagg/Parcels) returns "Token Required"; assessor.py
          uses it ONLY if secret `ada_arcgis_token` is set (best-effort field mapping). IDWR
          statewide Parcels layer was rejected (only PIN/OWNER, "cannot share", point query
          returns empty). Uses an ENVELOPE intersect (point-in-polygon is unreliable across SRs).
          NOTE: assessor is bonus enrichment — the Invest score does NOT depend on it (Redfin
          facts already carry assessment/tax/year/lot county-wide).
      [x] J3 Invest ranker — VERIFIED & DEPLOYED (UI 2026.06.18.9): GET /invest?area=&limit=
          ranks ACTIVE redfin listings by a transparent Flip/Value score (0-100) from data we
          already hold — weights: 45 below-area $/sqft (vs area median ppsf), 20 price cuts
          (listing_snapshots lag), 15 days_on_redfin, 20 list-vs-assessed (price:assessment
          ratio vs area-median ratio). Each row returns the signal breakdown. SQL CTEs
          (active/area_stat/cuts), area gated to ≥4 listings. Frontend _loadInvest() + _invCard()
          render score-badge cards + blue signal chips into #invest-list; #inv-go + Enter wired.
          CSS .inv-score (hot/warm/cool) + .inv-sig added. Verified: /invest?area=Boise returns
          ranked deals w/ signals; tab screenshot shows badges+chips legible; smoke PASS.
          REFINEMENT IDEA (later): filter to residential property_type so land/commercial
          outliers (0-bed, huge sqft) don't top the list purely on low $/sqft.
      [x] J4 Neighborhoods — VERIFIED & DEPLOYED (UI 2026.06.18.10): GET /neighborhoods scores
          Treasure-Valley areas (grouped by city = split_part(address,',',2), HAVING ≥8
          listings, centroid via AVG ST_Y/ST_X). Signals (renormalized weights): amenity
          vibrancy 30 (services/neighborhoods.py — OSM Overpass `out count;` of walkable
          cafes/restaurants/shops/parks within 1.5km, SEMAPHORE(2) to dodge 429s, cached 1wk),
          new-build% 15 (year_built≥2020 share), supply 15, + Walk Score 20 (if walkscore key)
          + families-w/-kids 20 (if census key). Returns area/lat/lng/score/signals/median_price/
          median_ppsf/new_build_pct/vibrancy/needs_keys. Frontend _loadNeigh()+_neighRow() render
          ranked rows (.neigh-row + score badge + .inv-sig chips + 📍 Map) into #neigh-list w/ a
          "add a key" note. VERIFIED: Boise 86 / Nampa 55 / Kuna 52 / Meridian 51 / Eagle 47…
          all 13 areas scored w/ vibrancy populated; tab screenshot clean; smoke PASS.
          NOTE first page load takes a few s (warms OSM cache); subsequent instant.
      [x] J5 Explore — VERIFIED & DEPLOYED (UI 2026.06.18.11): the flagship cross-domain
          family-adventure planner. services/offroad.py — USFS MVUM (apps.fs.usda.gov/arcx
          EDW/EDW_MVUM_01 MapServer, layer 2 Trails + 1 Roads), KEYLESS, UA header, ENVELOPE
          intersect (pad capped 1.0deg≈70mi), maps vehicle-permission fields (atv/motorcycle/
          fourwd_gt50/highclearance/truck/ohv → allows[]), dedupes by name, cached 1d. GET
          /explore?lat&lng&radius= (default Boise, 250mi) gathers 5 sections concurrently, each
          asyncio.wait_for(12s)+try/except→[]: campgrounds within radius (avail-flagged via
          DISTINCT ON availability_snapshots, available-first), offroad.near, area_context.parks
          (OSM — NOW CACHED 1d so it doesn't block), events within radius (starts_at>=now),
          weather.forecast. Frontend _loadExplore()+section renderers (.exp-sec/.exp-row/.exp-wx)
          into #explore-list; #exp-go wired. VERIFIED: /explore returns 14 camps + 20 MVUM trails
          + 8 places + 12 events + weather; full-page screenshot shows weather strip + all 4
          sections w/ vehicle chips + green "N nights available" chips; smoke PASS.
          PERF FIX: area_context.parks() was uncached → /explore hung up to 20s on Overpass
          throttle. Added a 1d parks cache + per-section 12s timeout. Now call1=1.9s, call2=0.02s.
          NOTE Explore first-load still ~2s (warms parks); e2e needs ≥3s settle to screenshot it.
  PHASE J COMPLETE (J0–J5 all verified). Decision-engine pages live: Invest / Neighborhoods /
  Explore, each feature-flag gated (Settings→Features), each graceful w/o optional keys.

## Phase A iter-2 polish (post-J) — IN PROGRESS
- [x] J3 refinement — VERIFIED & DEPLOYED (UI 2026.06.18.12): /invest now filters to
      residential flip candidates — WHERE beds>=1 AND sqft BETWEEN 500 AND 10000 AND
      property_type NOT ILIKE 'Vacant Land'/'%Multi-Family%'. Drops the 0-bed/11000sqft land
      parcels that gamed the below-$/sqft signal. Verified Boise top results are real homes
      (3bd/960, 1bd/576, 5bd/3400…); Invest screenshot shows photo cards; smoke PASS.
- [x] Map pricing-heatmap toggle — VERIFIED & DEPLOYED (UI 2026.06.18.13): "🔥 Price heatmap"
      checkbox on Map tab. renderPriceHeat() draws translucent circleMarkers (no lib) coloured
      on a blue→red hsl ramp by price percentile (p5–p95), in maps.layers.heat which is added
      FIRST so it sits beneath the pin/cluster panes. Radius scales with zoom. A floating
      #heat-legend ($lo … $hi gradient bar) shows the range. Toggling heat auto-enables the
      real-estate layer. VERIFIED both dark + light basemaps (4036 heat paths, legend visible,
      no JS errors, markers still on top); smoke PASS.
- [x] Queue done-row prune/filter — VERIFIED & DEPLOYED (UI 2026.06.18.14): loadQueue() now
      hides status='done' rows by default behind a "Show completed" toggle (#q-showdone in the
      Queue toolbar), with a banner "N active · M completed hidden". needs_approval/error/
      running/queued always visible. VERIFIED via DOM: banner "44 active · 156 completed hidden",
      Idaho State Parks needs_approval row + "Approve ▶" button present, toggle expands to 200
      rows; smoke PASS.
- [x] emoji→inline-SVG icon set (chrome) — VERIFIED & DEPLOYED (UI 2026.06.18.15): added an
      icon(name,size) helper + _ICONS map (Lucide-style, currentColor, MIT, no dep: home/tent/
      ticket/flame/truck/pin/bulb/compass/navigation) + hydrateIcons() that fills static
      [data-ic] placeholders in index.html. Swapped DECORATIVE chrome emoji → icons: map layer
      toggles (🏠🏕️🎫🔥), map filter labels, "📍 My location", dashboard "💡 Scout AI" + "💡 Camp
      near event" headers, Explore section headers (🏕️🚙📍🎫), AI sub-headers (🏠/🧭) + hotspot/
      trip bullets, all "📍 Map" links + the Locations chip pin. CSS .ico/[data-ic] baseline
      align. VERIFIED: 7/7 static icons hydrated, 6 .ico on map, 18 in Explore, no JS errors,
      crisp+aligned in screenshots; smoke PASS.
      DELIBERATE SCOPE: kept the COLORFUL type-taxonomy emoji (CAMP_ICON/ETYPE_ICON category
      glyphs in titles, notification-category ICON, KIND_LABEL, Leaflet map markers) + weather/
      WMO emoji — those are semantic + benefit from colour; line-icon chrome + colour type badges
      is a coherent, intentional split. (Could revisit map markers as SVG divIcons later.)
- [x] bento-grid dashboard — VERIFIED & DEPLOYED (UI 2026.06.18.16): #dashboard rewrapped into
      a `.bento` CSS grid (4-col, grid-template-areas): full-width stat band → full-width weather
      strip → big Trend tile + Scout AI tile side-by-side (2×2 each) → area-chart / events / camp
      row → full-width newest listings. .b-tile card chrome (panel/line/radius/shadow), lists
      capped 320px scroll. Collapses to 1-col @≤1000px. All original IDs preserved (JS untouched).
      VERIFIED desktop(1280) dark+light bento layout + mobile(390) clean 1-col stack, no overflow/
      clipping, all tiles populated, no JS errors; smoke PASS.

  *** Phase A iter-2 polish COMPLETE. *** All planned roadmap work (Phases A–J + polish) shipped
  & verified. Build = UI 2026.06.18.16, smoke PASS, auth FLAG OFF.

## Design-QA refinement loop (continuous, post-polish)
Each pass: pick a few tabs → screenshot desktop(1280)+mobile(390) dark+light → Read → critique
(sizing/tap-targets, WCAG contrast ≥4.5:1 body/≥3:1 large, dated elements, alignment/spacing,
overflow/clipping, empty/loading states) → fix the single worst issue → redeploy → re-shoot to
confirm → log the pass here. Rotate tabs. One verified fix per pass. Always leave a green build.
- (passes logged below)
- Pass 1 (UI .17) — tabs: Listings + Settings (desktop+mobile, dark+light). Settings/Listings
  layout sound (no errors). WORST ISSUE: photoless listing cards rendered a 190px flat empty
  box (just a faint emoji on solid --panel2) — across Listings/Invest/Map results it read as a
  broken/missing image + made grids look sparse. FIX: .zcard-noimg now uses a designed
  background (radial accent-tint glow + diagonal hatch over --panel2) + brighter glyph
  (opacity .55). VERIFIED: re-shot Listings — placeholder cards look intentional vs real-photo
  cards; smoke PASS. NEXT tabs to review: invest, neighborhoods, explore, campgrounds, events,
  locations, queue, modals.
- Pass 2 (UI .18) — tabs: Campgrounds + Events (desktop+mobile, dark+light). Both visually
  clean (pass-1 placeholder texture already helps the many photoless campground cards); filter
  bars/contrast fine. WORST ISSUE: both tabs rendered EVERY result at once — Campgrounds = 300
  cards = a 30,542px page (~34 screens); Events ~200. FIX: added renderCapped(el,items,render,
  emptyMsg,step=60) helper — renders 60 cards then a full-width "Show more (N more)" button that
  appends the next batch; wired into loadCampgrounds + loadEvents. VERIFIED via DOM: initial 60
  cards, list height 6091px (was 30542), "Show more (240 more)" present, click → 120, no errors;
  smoke PASS. NEXT tabs: invest, neighborhoods, explore (then locations, queue, modals, map).
- Pass 3 (UI .19) — tabs: Invest + Neighborhoods + Explore (desktop+mobile, dark+light). Layouts
  solid, chips wrap fine, Explore sections + weather render well, mobile clean. WORST ISSUE
  (WCAG): score badges (.inv-score) used white text on their colour fills — white on --warn
  #f5b73d ≈1.9:1 and on --good #22c55e ≈2:1 BOTH FAIL; the 'cool' fill (muted/text mix) also
  flipped with theme. FIX: dark text (#10233f, weight 800) on all badges + 'cool' now a fixed
  light slate #9fb1cf — high-contrast in both themes. VERIFIED: re-shot Neighborhoods, green +
  amber badges show dark legible numbers (~8-10:1); smoke PASS. NEXT tabs: locations + queue →
  modals (listing/campground/event) → map → dashboard.
- Pass 4 (UI .20) — tabs: Locations + Queue (desktop+mobile, dark+light). Both clean & well-
  built (queue Show-completed prune + needs_approval Idaho row + noVNC area all good; Locations
  add-bar + source-chip cards solid). Minor real issue: the destructive "Remove" on Location
  cards was an accent link IDENTICAL to "Pause" (accidental-click risk). FIX: added .link-danger
  (color var(--bad)) on Remove. VERIFIED: computed color rgb(239,68,68); screenshot shows Pause
  (blue) vs Remove (red) clearly distinct; smoke PASS. NEXT tabs: modals (listing/campground/
  event) → map (heatmap legibility) → dashboard/route.
- Pass 5 (UI .21) — DETAIL MODALS (listing/campground/event, desktop+mobile, dark+light).
  Modals fit 390 well, close button reachable, facts grids + buttons solid, placeholder hero
  on photoless items good. WORST ISSUE: long unbroken values (e.g. a campground `website` URL
  https://11bridgescampground.ca/) overflowed/clipped the facts value column at the modal edge
  on mobile. FIX: `.kv > div, .facts > div { min-width:0; overflow-wrap:anywhere }` so long
  strings wrap. VERIFIED: campground modal — URL wraps onto 2 lines, modal-body horiz overflow
  = 0px (was clipping); smoke PASS. NEXT tabs: map (markers/clusters/heatmap/price-label
  legibility dark+light, filter bar) → dashboard + route → rotate back.
- Pass 6 (UI .21, no change) — MAP tab (desktop+mobile, dark+light, +heatmap). NO FIX — CLEAN.
  Verified: layer-toggle bar line icons (home/tent/ticket/flame) render crisp (14px, muted-blue
  stroke — the "dark squares" worry was just mobile downscaling; DOM-confirmed hasSvg+size+stroke);
  clusters legible on both basemaps; price heatmap + legend work desktop AND mobile; results
  column + zoom/center controls fine; no overflow. Map was heavily iterated in phases #6-9 — it's
  solid. Rotated without inventing churn. NEXT tabs: ROUTE (never reviewed — prime target) +
  DASHBOARD bento re-scan; then a cross-tab consistency sweep (heading sizes/card radii/spacing).
- Pass 7 (UI .22) — ROUTE (first review) + DASHBOARD re-scan (desktop+mobile, dark+light).
  Route map inits fine (495px desktop / 462 mobile, not collapsed); Dashboard bento intact, no
  regression; heading system verified CONSISTENT (uppercase muted section labels 13px base /
  15px in tiles, used the same across bento + Explore + Settings). WORST ISSUE: in the Route
  .form-grid (flex-direction:column on every label) the "Open house only" CHECKBOX floated
  ABOVE its text instead of inline, breaking the form rhythm. FIX: `.form-grid label:has(input
  [type=checkbox]) { flex-direction:row; align-items:center; gap:8px }`. VERIFIED: computed
  flex-direction=row, element shot shows box+label inline; smoke PASS. NEXT: CROSS-TAB
  CONSISTENCY sweep (card border-radius, spacing rhythm, button styles, empty-state wording),
  then rotate back through tabs for any regressions.
- Pass 8 (UI .23) — CROSS-TAB CONSISTENCY sweep, dimension = corner-radius/shadow. Shadows
  already consistent (everything uses var(--shadow)/--shadow-lg). Radius: --radius 16px is the
  card token and ALL major cards use it (.card/.b-tile/.zcard/.neigh-row/.exp-wx/.ai-card) —
  EXCEPT .modal-card was an orphan 14px, and .summary/.gcard/.exp-row/.banner hardcoded 10px
  instead of --radius-sm. FIX: .modal-card 14px→var(--radius) (16px, matches cards — only visual
  change); .summary/.gcard/.exp-row/.banner 10px→var(--radius-sm) (value-identical, tokenized).
  VERIFIED: modal-card computed radius=16px, no JS errors, modal renders clean; smoke PASS.
  NEXT consistency dimensions to rotate: (b) button styles (.btn/.ghost heights/padding across
  all the action buttons), (c) empty-state/loading wording + style, (d) spacing rhythm.
- Pass 9 (UI .24) — CROSS-TAB CONSISTENCY, dimensions = buttons + loading states. BUTTONS:
  audited every action button — all use the system classes (primary `button`/.btn, .ghost,
  .danger); no hardcoded-padding outliers or default-vs-styled mismatches; ghost/primary choices
  defensible (incl. calm ghost Save in dense settings rows). Buttons = CONSISTENT, no fix.
  PIVOTED to LOADING STATES, found a real gap: newer tabs show a muted .hint loader but 5 older
  spots set a BARE unstyled `innerHTML = "Loading…"` (modal-body, trend-chart, l-list, c-list,
  e-list). FIX: all 5 → `empty("Loading…")` (muted .hint, matching newer loaders + empty states).
  VERIFIED: node check, 5/5 replaced, camp tab loads 60 cards, no JS errors; smoke PASS.
  NEXT dimensions: (d) spacing rhythm (section margins/gaps/tile padding), then empty-state
  WORDING voice; then rotate back through tabs for regressions.
- Pass 10 (UI .25) — CONSISTENCY, dimensions = spacing rhythm + empty-state wording. SPACING:
  row-list gaps are consistent (.list gap 10, .neigh-row mb 10) EXCEPT .exp-row mb 7px (3px
  tighter) — noted as a trivial nit, not worth churn. WORDING: empty() voice is mostly "No
  <thing> …"; the one terse outlier was the campground-reservation search → "No results."
  FIX: reworded to "No campgrounds found — try another name." (matches the app voice + gives a
  next step). VERIFIED: smoke PASS; /campgrounds/search?q=Boise still returns results (Track flow
  intact); empty string only shows on 0 matches. ("—" AI-column empties left as-is — compact
  "none" under each sub-header, appropriate.)

  *** DESIGN-QA LOOP AT STEADY STATE (after 10 passes). *** All 12 tabs + modals reviewed; 9
  real fixes shipped (placeholder texture, list render cap, badge WCAG contrast, Remove danger
  colour, modal URL wrap, Route checkbox row, radius token consolidation, loading-state unify,
  empty-state wording) + clean audits of Map, buttons, shadows. Remaining findings are 3px-level.
  GOING FORWARD: the loop shifts to a LONGER-INTERVAL regression watch (~30 min) — re-screenshot
  tabs, only fix genuine regressions, else log "clean". No forced churn. Build = UI 2026.06.18.25,
  smoke PASS, auth FLAG OFF.

## Regression watch (custodial, ~30-min cadence)
- Watches ~08:05–~21:13 (15×) all CLEAN, no changes — health ok/db up, smoke PASS (counts ≥ floors;
  steady ~5407/3583/211 then GREW to ~5576/3583/261 via recurring scrapes — growth healthy), 0
  backend errors, scrape_queue healthy (40-43 queued, growing done count, no error/blocked), Idaho
  campgrounds_captcha parked, secrets=0/no user action; rotating tab spot-checks (all 12 tabs) render
  correct dark+light, no JS errors. [cadence widened to hourly after the 4th clean watch; server /tmp
  non-persistent → re-push smoke.sh/rw.py when cleared; OSM vibrancy cache is in-process → cold after
  a backend restart, transient loader is harmless.]
  (Aside: this session also created the private GitHub repo jaymart1983/scout + blocking CI
  [gitleaks/bandit/pip-audit] + Dependabot and hardened the scanner findings — all in-repo only;
  the live app at UI .25 is untouched. See memory [[github-repo]].)
- Watch @ ~22:16 (hourly) — CLEAN. health ok/db up; smoke PASS (5407/3583/211 ≥ floors, steady);
  0 backend errors last 65m; scrape_queue 43 queued / 2421 done / 1 needs_approval (Idaho parked),
  no error/blocked. secrets=0, no user action. Visual spot-check map(light)+listings(dark) UI .25
  — clusters/toolbar/results + listing cards render correct, no regression, no JS errors. No
  changes made. → 16 consecutive clean watches.
- Watch @ ~23:18 (hourly) — CLEAN. health ok/db up; smoke PASS — counts GREW (listings 5407→5576
  +169, events 211→261 +50, camp 3583 steady): recurring daily scrapes ingesting fresh records,
  HEALTHY not a regression (Settings notifications show today's "New listings" alerts per city).
  0 backend errors last 65m; scrape_queue 43 queued / 2494 done / 1 needs_approval (Idaho parked),
  no error/blocked. secrets=0, no user action. Visual spot-check route(dark)+settings(light) UI .25
  — render correct, no regression, no JS errors. No changes made. → 17 consecutive clean watches.
- Watch @ ~00:21 (hourly) — CLEAN. health ok/db up; smoke PASS (5576/3583/261 ≥ floors, holding at
  the new higher levels); 0 backend errors last 65m; scrape_queue 43 queued / 2560 done / 1
  needs_approval (Idaho parked), no error/blocked. secrets=0, no user action. Visual spot-check
  queue(dark)+camp(light) UI .25 — active-jobs list + campground cards render correct, no regression,
  no JS errors. No changes made. → 18 consecutive clean watches.
- Watch @ ~01:24 (hourly) — CLEAN. health ok/db up; smoke PASS (5576/3583/261 ≥ floors, steady);
  0 backend errors last 65m; scrape_queue 43 queued / 2624 done / 1 needs_approval (Idaho parked),
  no error/blocked. secrets=0, no user action. Visual spot-check dashboard(light)+invest(dark) UI .25
  — bento grid (stat band reflects grown data) + invest cards render correct, no regression, no JS
  errors. No changes made. → 19 consecutive clean watches.
- Watch @ ~02:27 (hourly) — CLEAN. health ok/db up; smoke PASS (5576/3583/261 ≥ floors, steady);
  0 backend errors last 65m; scrape_queue 42 queued / 2691 done / 1 needs_approval (Idaho parked),
  no error/blocked. secrets=0, no user action. Visual spot-check neighborhoods(dark, warmed)+events
  (light) UI .25 — ranked rows w/ badges + event cards render correct, no regression, no JS errors.
  No changes made. → 20 consecutive clean watches.
- Watch @ ~03:29 (hourly) — CLEAN. health ok/db up; smoke PASS (5576/3583/261 ≥ floors, steady);
  0 backend errors last 65m; scrape_queue 43 queued / 2757 done / 1 needs_approval (Idaho parked),
  no error/blocked. secrets=0, no user action. Visual spot-check explore(dark, warmed)+locations
  (light) UI .25 — all 5 explore sections + location cards (Pause/Remove colours hold) render
  correct, no regression, no JS errors. No changes made. → 21 consecutive clean watches.
- Watch @ ~04:31 (hourly) — CLEAN. health ok/db up; smoke PASS (5576/3583/261 ≥ floors, steady);
  0 backend errors last 65m; scrape_queue 42 queued / 2814 done / 1 needs_approval (Idaho parked),
  no error/blocked. secrets=0, no user action. Visual spot-check map(dark)+listings(light) UI .25
  — clusters/toolbar + listing cards render correct, no regression, no JS errors. No changes made.
  → 22 consecutive clean watches.
- Watch @ ~05:33 (hourly) — CLEAN. health ok/db up; smoke PASS (5576/3583/261 ≥ floors, steady);
  0 backend errors last 65m; scrape_queue 42 queued / 2870 done / 1 needs_approval (Idaho parked),
  no error/blocked. secrets=0, no user action. Visual spot-check route(dark)+settings(light) UI .25
  — route form+map + settings panels render correct, no regression, no JS errors. No changes made.
  → 23 consecutive clean watches.
- Watch @ ~06:35 (hourly) — CLEAN. health ok/db up; smoke PASS (5576/3583/261 ≥ floors, steady);
  0 backend errors last 65m; scrape_queue 41 queued / 2926 done / 1 needs_approval (Idaho parked),
  no error/blocked. secrets=0, no user action. Visual spot-check queue(dark)+camp(light) UI .25 —
  active-jobs list (shows scrapes ingesting: Boise +64 new, Eagle +14 new) + campground cards
  render correct, no regression, no JS errors. No changes made. → 24 consecutive clean watches.
- Watch @ ~07:37 (hourly) — CLEAN. health ok/db up; smoke PASS (5576/3583/261 ≥ floors, steady);
  0 backend errors last 65m; scrape_queue 41 queued / 2979 done / 1 needs_approval (Idaho parked),
  no error/blocked. secrets=0, no user action. Visual spot-check dashboard(dark)+invest(light) UI .25
  — full bento grid + invest cards render correct, no regression, no JS errors. No changes made.
  → 25 consecutive clean watches.
- Watch @ ~08:39 (hourly) — CLEAN. health ok/db up; smoke PASS (5576/3583/261 ≥ floors, steady);
  0 backend errors last 65m; scrape_queue 42 queued / 3032 done / 1 needs_approval (Idaho parked),
  no error/blocked. secrets=0, no user action. Visual spot-check neighborhoods(light, warmed)+events
  (dark) UI .25 — ranked rows + event cards render correct, no regression, no JS errors. No changes
  made. → 26 consecutive clean watches.

*** REGRESSION-WATCH LOOP STOPPED at user request (2026-06-19, after 26 consecutive CLEAN watches).
App healthy + verified-good at UI 2026.06.18.25 (health ok, smoke PASS, scheduler healthy, data
growing ~5576/3583/261). Pending hourly wakeup cancelled; no further auto-runs. To resume a manual
check anytime: `source /tmp/scout_env.sh` then `ssh_run 'bash /tmp/smoke.sh'` (re-push smoke.sh from
scout/tools/ if /tmp was cleared). Optional follow-ups still open: approve+solve parked Idaho CAPTCHA;
add API keys (Anthropic/Census/WalkScore); enable auth (login page + SCOUT_AUTH_REQUIRED=true);
recover 008_secrets/009_users migrations + Tier-2 boot-smoke CI. ***
  Then: CONTINUOUS DESIGN-QA loop (screenshot every tab desktop+mobile dark+light → critique
  sizing/contrast(WCAG)/dated/alignment → fix → re-shoot → log here), indefinitely.
      Then Phase A iter-2 polish (bento dashboard, emoji→SVG markers, pricing heatmap,
      Queue done-row prune). NOTE nav has 12 tabs now (scrolls) — consider grouping later.
  (NOTE: the duplicate "- [ ] D..J" checklist that used to live here was stale — all of
   D–I are DONE above; only J4/J5 + Phase-A-iter-2 polish remain.)

## Secrets / to report in the morning
- AUTH default login (auth is BUILT but DISABLED): email jay.mart.09@gmail.com /
  password  → see CREDENTIALS.local.txt (git-ignored; not committed).
  Auth is OFF (SCOUT_AUTH_REQUIRED unset → app fully open, no lockout). To ENABLE:
  set env SCOUT_AUTH_REQUIRED=true on scout-backend-1 (recreate container w/ the env or
  add to compose) AND add a login page in the UI (deferred) — otherwise the WebView would
  get 401 with no way to sign in. JWT secret = the /app/secret.key file (same as the
  key store). A throwaway TOTP secret was set during testing (totp_enabled=false) — just
  re-enroll via /auth/totp/enroll.

## Open issues / deferred
- (none yet)

## Next action
Build scout/tools/smoke.sh + e2e.py, confirm harness works, then start Phase A.
