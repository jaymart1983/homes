"use strict";
// Scout web UI. Same-origin API (served by the backend / proxied by Caddy).
const $ = (s) => document.querySelector(s);
const $$ = (s) => Array.from(document.querySelectorAll(s));
const esc = (s) => (s == null ? "" : String(s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;"}[c])));
const fmtMoney = (n) => (n == null ? "—" : "$" + Number(n).toLocaleString());
const milesFromM = (m) => (m == null ? "" : (m / 1609.34).toFixed(1) + " mi");

async function api(path, opts) {
  const r = await fetch(path, opts);
  // Server requires auth and our session is missing/expired → surface the login overlay.
  if (r.status === 401 && !String(path).startsWith("/auth")) { showLogin(); throw new Error("auth required"); }
  if (!r.ok) {
    const txt = await r.text();
    // 403 = your role lacks a permission: surface the server's plain-English reason.
    if (r.status === 403) { let d = txt; try { d = JSON.parse(txt).detail || txt; } catch {} throw new Error(d); }
    throw new Error(path + " -> " + r.status + " " + txt.slice(0, 200));
  }
  const ct = r.headers.get("content-type") || "";
  return ct.includes("json") ? r.json() : r.text();
}
function errMsg(e) {   // "…/path -> 400 {"detail":"x"}" → "x"
  const m = String(e && e.message || e).replace(/^.*?-> \d+ /, "");
  try { return JSON.parse(m).detail || m; } catch { return m; }
}

// ---------- access control ----------
// Mirrors the server's role permissions so pages and buttons you can't use are hidden.
// Purely cosmetic: every API route checks the same permissions server-side.
let _me = null;
const can = (p) => !_me || !_me.auth_required || _me.permissions.includes("*") || _me.permissions.includes(p);
const canAny = (...ps) => ps.some(can);
const TAB_PERM = { dashboard: "dashboard:view", map: "map:view", route: "route:view", listings: "listings:view",
  camp: "camp:view", events: "events:view", news: "news:view", research: "research:view", invest: "invest:view",
  neighborhoods: "neighborhoods:view", explore: "explore:view", locations: "locations:view", queue: "queue:view",
  settings: "settings:view", mail: "mail:view", automations: "automations:view" };
async function loadMe() {
  try { _me = await api("/auth/me"); } catch { _me = null; }
  const pb = $("#profile-btn");
  if (pb) { pb.hidden = !(_me && _me.email); if (_me && _me.email) pb.textContent = _me.email[0].toUpperCase(); }
  applyAccess();
  return _me;
}
function applyAccess() {
  $$("#tabs button[data-tab]").forEach(b => {
    const t = b.dataset.tab; if (t === "profile") return;
    const perm = t.startsWith("page-") ? "data:view" : TAB_PERM[t];
    if (perm) b.classList.toggle("no-access", !can(perm));
  });
  $$("[data-perm]").forEach(el => { el.hidden = !can(el.dataset.perm); });
  const sub = (id, ok) => { const e = $(id); if (e) e.hidden = !ok; };
  sub("#integ-subtab-btn", can("admin:secrets"));
  sub("#admin-subtab-btn", canAny("admin:users", "admin:tokens"));
  sub("#roles-subtab-btn", can("admin:roles"));
  const sa = $("#set-subtabs button.active");
  if (sa && sa.hidden) { const v = $$("#set-subtabs button").find(b => !b.hidden); if (v) v.click(); }
  // never leave someone parked on a page their role can't open
  const usable = b => !b.hidden && !b.classList.contains("no-access") && b.style.display !== "none";
  const active = $("#tabs button.active");
  if (active && active.dataset.tab !== "profile" && !usable(active)) {
    const first = $$("#tabs button[data-tab]").find(b => b.dataset.tab !== "profile" && usable(b));
    if (first) activateTab(first);
  }
}
// ---- IndexedDB-backed cache (large, disk-based quota; works in the WebView too).
// Replaces the old ~5 MB localStorage cache that thrashed on big map payloads. ----
let _idb;
function _idbOpen() {
  if (_idb) return _idb;
  _idb = new Promise((res, rej) => {
    let r; try { r = indexedDB.open("scout-cache", 1); } catch (e) { return rej(e); }
    r.onupgradeneeded = () => r.result.createObjectStore("kv");
    r.onsuccess = () => res(r.result);
    r.onerror = () => rej(r.error);
  }).catch(() => null);
  return _idb;
}
async function _idbGet(key) {
  const db = await _idbOpen(); if (!db) return null;
  return new Promise(res => { const t = db.transaction("kv").objectStore("kv").get(key);
    t.onsuccess = () => res(t.result || null); t.onerror = () => res(null); });
}
async function _idbSet(key, val) {
  const db = await _idbOpen(); if (!db) return;
  return new Promise(res => { const tx = db.transaction("kv", "readwrite");
    tx.objectStore("kv").put(val, key); tx.oncomplete = () => res(); tx.onerror = () => res(); });
}
async function _idbKeys() {
  const db = await _idbOpen(); if (!db) return [];
  return new Promise(res => { const t = db.transaction("kv").objectStore("kv").getAllKeys();
    t.onsuccess = () => res(t.result || []); t.onerror = () => res([]); });
}
async function _idbDel(keys) {
  const db = await _idbOpen(); if (!db || !keys.length) return;
  const s = db.transaction("kv", "readwrite").objectStore("kv"); keys.forEach(k => s.delete(k));
}
async function cget(path, ttl = 600000, force = false) {
  const fresh = force ? null : await _idbGet(path);
  if (fresh && (Date.now() - fresh.t) < ttl) return fresh.data;
  try {
    const data = await api(path);
    _idbSet(path, { t: Date.now(), data });        // fire-and-forget write
    if (Math.random() < 0.04) pruneCache();
    return data;
  } catch (e) {
    const stale = fresh || await _idbGet(path);     // serve stale on network error
    if (stale) return stale.data;
    throw e;
  }
}
async function pruneCache() {                        // IDB has lots of room — only trim when large
  const keys = await _idbKeys();
  if (keys.length <= 500) return;
  const rows = [];
  for (const k of keys) { const v = await _idbGet(k); rows.push([k, (v && v.t) || 0]); }
  rows.sort((a, b) => a[1] - b[1]);
  await _idbDel(rows.slice(0, rows.length - 400).map(([k]) => k));
}
async function dropCache(prefix) {                   // invalidate cached paths by prefix
  const keys = await _idbKeys();
  await _idbDel(keys.filter(k => k.startsWith(prefix)));
}
// one-time: clear the old localStorage cache entries (now superseded by IndexedDB)
try { Object.keys(localStorage).filter(k => k.startsWith("scout:/")).forEach(k => localStorage.removeItem(k)); } catch {}
const thumb = (u, w=64, h=48) => u ? `<img src="${esc(u)}" loading="lazy" style="display:block;width:${w}px;height:${h}px;object-fit:cover;border-radius:6px;margin-bottom:6px">` : "";
const link = (u, t) => u ? `<a href="${esc(u)}" target="_blank" rel="noopener">${esc(t || "open ↗")}</a>` : "";
function row(left, sub, right) {
  return `<div class="row"><div class="row-main">${left}${sub ? `<div class="sub">${sub}</div>` : ""}</div>${right ? `<div class="right">${right}</div>` : ""}</div>`;
}
const empty = (t) => `<div class="hint">${esc(t)}</div>`;

// Render a long list incrementally so the page isn't tens of thousands of px tall on load:
// show `step` cards, then a full-width "Show more" button that appends the next batch.
function renderCapped(el, items, render, emptyMsg = "Nothing found.", step = 60) {
  el.innerHTML = "";
  if (!items.length) { el.innerHTML = empty(emptyMsg); return; }
  let n = 0;
  const more = () => {
    const old = el.querySelector(".show-more"); if (old) old.remove();
    el.insertAdjacentHTML("beforeend", items.slice(n, n + step).map(render).join(""));
    n += step;
    if (n < items.length) {
      el.insertAdjacentHTML("beforeend",
        `<button class="ghost show-more" style="grid-column:1/-1;justify-self:center;margin-top:6px">Show more (${items.length - n} more)</button>`);
      el.querySelector(".show-more").onclick = more;
    }
  };
  more();
}

// Lucide-style inline-SVG line icons (MIT, no dependency). currentColor → themes itself.
const _ICONS = {
  home: '<path d="m3 9 9-7 9 7v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><path d="M9 22V12h6v10"/>',
  tent: '<path d="M3.5 21 14 3"/><path d="M20.5 21 10 3"/><path d="M15.5 21 12 15l-3.5 6"/><path d="M2 21h20"/>',
  ticket: '<path d="M2 9a3 3 0 0 1 0 6v2a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-2a3 3 0 0 1 0-6V7a2 2 0 0 0-2-2H4a2 2 0 0 0-2 2Z"/><path d="M13 5v2"/><path d="M13 17v2"/><path d="M13 11v2"/>',
  flame: '<path d="M8.5 14.5A2.5 2.5 0 0 0 11 12c0-1.38-.5-2-1-3-1.072-2.143-.224-4.054 2-6 .5 2.5 2 4.9 4 6.5 2 1.6 3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.153.433-2.294 1-3a2.5 2.5 0 0 0 2.5 2.5z"/>',
  truck: '<path d="M14 18V6a2 2 0 0 0-2-2H4a2 2 0 0 0-2 2v11a1 1 0 0 0 1 1h2"/><path d="M15 18H9"/><path d="M19 18h2a1 1 0 0 0 1-1v-3.65a1 1 0 0 0-.22-.624l-3.48-4.35A1 1 0 0 0 17.52 8H14"/><circle cx="17" cy="18" r="2"/><circle cx="7" cy="18" r="2"/>',
  pin: '<path d="M20 10c0 6-8 12-8 12s-8-6-8-12a8 8 0 0 1 16 0Z"/><circle cx="12" cy="10" r="3"/>',
  bulb: '<path d="M15 14c.2-1 .7-1.7 1.5-2.5 1-.9 1.5-2.2 1.5-3.5A6 6 0 0 0 6 8c0 1 .2 2.2 1.5 3.5.7.7 1.3 1.5 1.5 2.5"/><path d="M9 18h6"/><path d="M10 22h4"/>',
  compass: '<circle cx="12" cy="12" r="10"/><polygon points="16.24 7.76 14.12 14.12 7.76 16.24 9.88 9.88 16.24 7.76"/>',
  navigation: '<polygon points="3 11 22 2 13 21 11 13 3 11"/>',
};
function icon(name, size = 16) {
  const p = _ICONS[name]; if (!p) return "";
  return `<svg class="ico" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${p}</svg>`;
}
// Fill static [data-ic="name"] placeholders (in index.html) with inline SVG.
function hydrateIcons(root = document) {
  root.querySelectorAll("[data-ic]").forEach(e => {
    e.innerHTML = icon(e.dataset.ic, e.dataset.icsz ? +e.dataset.icsz : 16);
  });
}

// A tile row: optional thumbnail + clickable title -> detail modal; source link right.
function tile(type, id, title, sub, sourceUrl, sourceLabel, thumbUrl) {
  return `<div class="row">
    <div class="row-main" style="display:flex;gap:10px;align-items:center">
      ${thumbUrl ? `<img class="tile-thumb" loading="lazy" src="${esc(thumbUrl)}" alt="">` : ""}
      <div style="min-width:0">
        <div class="tile-title" data-mt="${type}" data-mi="${esc(id)}">${esc(title)}</div>
        ${sub ? `<div class="sub">${sub}</div>` : ""}
      </div>
    </div>
    <div class="right">${sourceUrl ? link(sourceUrl, sourceLabel || "source ↗") : ""}</div>
  </div>`;
}
// Big Zillow-style card (image on top) for the Listings/Campgrounds/Events grids.
function card(type, id, title, sub, sourceUrl, sourceLabel, thumbUrl, fallback = "🏠", extra = "", lat = null, lng = null) {
  const mapLink = (lat != null && lng != null)
    ? `<a href="#" onclick="Scout.showOnMap(${lat},${lng},'${type}','${esc(id)}');return false">${icon("pin")} Map</a>` : "";
  const links = [mapLink, sourceUrl ? link(sourceUrl, sourceLabel || "source ↗") : "", extra]
    .filter(Boolean).join(" · ");
  return `<div class="zcard">
    <div class="zcard-img" data-mt="${type}" data-mi="${esc(id)}">
      ${thumbUrl ? `<img loading="lazy" src="${esc(thumbUrl)}" alt="">` : `<div class="zcard-noimg">${fallback}</div>`}
    </div>
    <div class="zcard-body">
      <div class="tile-title" data-mt="${type}" data-mi="${esc(id)}">${esc(title)}</div>
      ${sub ? `<div class="sub">${sub}</div>` : ""}
      ${links ? `<div class="zcard-src">${links}</div>` : ""}
    </div>
  </div>`;
}
// Delegated click: anything carrying data-mi opens the detail modal (but let real
// links — e.g. the "source ↗" anchor — do their own thing).
document.addEventListener("click", (e) => {
  if (e.target.closest("a")) return;
  const t = e.target.closest("[data-mi]"); if (!t) return;
  openModal(t.dataset.mt, t.dataset.mi);
});
$("#modal-close").onclick = () => $("#modal").style.display = "none";
$("#modal").addEventListener("click", (e) => { if (e.target.id === "modal") $("#modal").style.display = "none"; });

const kv = (k, v) => (v == null || v === "" ? "" : `<div class="k">${esc(k)}</div><div>${v}</div>`);
// Cross-site lookups by address (we only store the Redfin URL).
// Zillow has a public address-search URL (…_rb/); Homes.com does not, so we link to
// its city page (always valid) derived from the address "street, City, ST, ZIP".
function listingExtUrls(address) {
  if (!address) return {};
  const zillow = "https://www.zillow.com/homes/" + encodeURIComponent(address.replace(/,/g, "").trim().replace(/\s+/g, "-")) + "_rb/";
  let homes = "";
  const parts = address.split(",").map(s => s.trim()).filter(Boolean);
  if (parts.length >= 3) {
    const city = parts[1], st = (parts[2].match(/[A-Za-z]{2}/) || [""])[0];
    if (city && st) homes = "https://www.homes.com/" + (city + "-" + st).toLowerCase().replace(/\s+/g, "-") + "/";
  }
  return { zillow, homes };
}
function extListingLinks(address) {  // buttons, for the detail modal action row
  const u = listingExtUrls(address);
  return (u.zillow ? `<a class="btn ghost" target="_blank" href="${u.zillow}">Zillow ↗</a>` : "")
       + (u.homes ? `<a class="btn ghost" target="_blank" href="${u.homes}">Homes.com ↗</a>` : "");
}
async function openModal(type, id) {
  const ep = { listing: "/listings/detail", campground: "/campgrounds/detail", event: "/events/detail" }[type];
  const body = $("#modal-body"); body.innerHTML = empty("Loading…"); $("#modal").style.display = "flex";
  const token = type + ":" + id; state.modalToken = token;
  let d; try { d = await api(ep + "?id=" + encodeURIComponent(id)); }
  catch (e) { body.innerHTML = empty(e.message); return; }
  const nav = (d.lat && d.lng) ? `<a class="btn" target="_blank" href="https://www.google.com/maps/dir/?api=1&destination=${d.lat},${d.lng}&travelmode=driving">🧭 Navigate</a>` : "";
  const src = d.url ? `<a class="btn ghost" target="_blank" href="${esc(d.url)}">${esc(d.source_label || "Open source ↗")}</a>` : "";
  if (type === "listing") {
    const renderListing = () => {
      const f = d.facts || {};
      const stat = [d.beds != null ? `${d.beds} bd` : "", d.baths != null ? `${d.baths} ba` : "",
        d.sqft ? `${(+d.sqft).toLocaleString()} sqft` : "", f.lot_size ? `${esc(f.lot_size)} lot` : ""]
        .filter(Boolean).join('<span class="dot">·</span>');
      const pending = !d._detailDone && !Object.keys(f).length;
      const facts = pending
        ? `<div class="hint" style="margin:14px 0">⏳ Fetching property details…</div>`
        : `<div class="facts">
            ${kv("Property type", esc(f.property_type))}${kv("Year built", f.year_built)}
            ${kv("Lot size", esc(f.lot_size))}${kv("HOA dues", esc(f.hoa))}
            ${kv("Price / sqft", f.price_per_sqft ? "$" + (+f.price_per_sqft).toLocaleString() : "")}
            ${kv("Days on Redfin", f.days_on_redfin)}
            ${kv("Property tax", f.tax_amount ? fmtMoney(Math.round(f.tax_amount)) + (f.tax_year ? ` (${f.tax_year})` : "") : "")}
            ${kv("Tax assessment", f.assessment ? fmtMoney(f.assessment) : "")}
            ${kv("Status", esc(d.status))}${kv("Open house", d.is_open_house ? "Yes" : "")}
            ${kv("Listed", fmtDate(d.first_seen))}${kv("Agent", esc(d.agent))}
          </div>`;
      const inactive = ["off_market", "sold"].includes(d.status)
        ? `<span class="tag off">${d.status === "sold" ? "Sold" : "Off market"}</span>` : "";
      body.innerHTML = heroBlock(d.thumbnail_url, "🏠")
        + `<div class="modal-pad">
            <div class="m-price">${fmtMoney(d.price)} ${inactive}</div>
            <div class="m-addr">${esc(d.address || d.id)}</div>
            ${stat ? `<div class="stat-strip">${stat}</div>` : ""}
            <div class="modal-actions">${nav}${src}${extListingLinks(d.address)}
              ${aiOn() && can("ai:use") ? `<button class="ghost" onclick="Scout.listingTake('${esc(d.id)}')" title="AI investor take">✨ AI take</button>` : ""}
              ${can("research:edit") ? `<button class="ghost" onclick="Scout.linkToResearch('${esc(d.id)}')" title="Track this listing in Research">🔬 Research</button>` : ""}</div>
            <div id="ai-take-box"></div>
            ${facts}
            ${d._area ? `<h3>Area</h3><div class="kv">${d._area}</div>` : ""}
            ${d.snapshots && d.snapshots.length > 1 ? `<h3>Price history</h3><div class="list">${
              d.snapshots.map(s => row(fmtMoney(s.price), esc(s.status || ""), fmtDate(s.observed_at))).join("")}</div>` : ""}
          </div>`;
    };
    renderListing();
    if (!d.thumbnail_url || !Object.keys(d.facts || {}).length) pullListingDetail(d, token, renderListing);
    pullListingContext(d, token, renderListing);
  } else if (type === "campground") {
    const today = new Date().toISOString().slice(0, 10);
    const wk = new Date(Date.now() + 7 * 864e5).toISOString().slice(0, 10);
    const watching = (d.watches || []).filter(w => w.enabled !== false);
    const resSection = d.is_reservation ? `
      <h3>Availability & monitoring</h3>
      <div class="toolbar">
        <label>From<input id="cg-av-start" type="date" value="${today}"></label>
        <label>To<input id="cg-av-end" type="date" value="${wk}"></label>
        <button id="cg-av-check">Check availability</button>
        <button id="cg-av-watch" class="ghost">Monitor for openings</button>
      </div>
      ${watching.length ? `<div class="sub">🔔 Monitoring: ${watching.map(w => esc(w.start_date + "→" + w.end_date)).join(", ")}</div>` : ""}
      <div id="cg-av-result" class="hint">Pick dates, then Check (live from recreation.gov) or Monitor (push when sites open).</div>` : "";
    body.innerHTML = heroBlock(d.image, "🏕️") + `<div class="modal-pad">
      <h2>🏕️ ${esc(d.display_name || d.name)}</h2>
      <div class="modal-actions">${nav}${src}</div>
      <div class="kv">${kv("Type", esc(d.type))}
      ${kv("Location", esc([d.city, d.state].filter(Boolean).join(", ")))}
      ${kv("Source", esc(d.provider === "osm" ? "OpenStreetMap" : d.provider))}
      ${kv("Lat/Lng", `${d.lat?.toFixed(5)}, ${d.lng?.toFixed(5)}`)}
      ${Object.entries(d.meta || {}).filter(([k]) => !["city","state","preview_image_url"].includes(k)).map(([k, v]) => kv(k, esc(v))).join("")}</div>
      ${resSection}</div>`;
    if (d.is_reservation) wireCampAvailability(d.id);
  } else {
    body.innerHTML = heroBlock(d.image, "🎫") + `<div class="modal-pad">
      <h2>${esc(d.title)}</h2>
      <div class="modal-actions">${nav}${src}</div>
      <div class="kv">${kv("Type", esc(d.type))}${kv("When", fmtDate(d.starts_at))}${kv("Ends", fmtDate(d.ends_at))}
      ${kv("Venue", esc(d.venue))}${kv("Area", esc(d.area))}${kv("Source", esc(d.source))}
      ${kv("Address", esc((d.meta || {}).address))}</div>
      ${(d.meta || {}).description ? `<p class="hint">${esc(d.meta.description)}</p>` : ""}</div>`;
  }
}
const fmtDate = (s) => s ? new Date(s).toLocaleString() : "";
const thumbImg = (u) => u ? `<img class="hero" src="${esc(u)}" alt="">` : "";
// Full-bleed hero block at the top of a modal (photo or emoji fallback).
function heroBlock(u, fb) {
  return `<div class="modal-hero">${u ? `<img src="${esc(u)}" alt="">` : `<div class="modal-hero-fb">${fb}</div>`}</div>`;
}
// Patch a freshly-fetched photo into any visible card tiles for this listing id.
function patchTiles(id, photo) {
  document.querySelectorAll('.zcard-img[data-mi="' + CSS.escape(id) + '"]').forEach(el => {
    if (!el.querySelector("img")) el.innerHTML = `<img loading="lazy" src="${esc(photo)}" alt="">`;
  });
}
// On-demand: pull a listing's facts + photo now, then re-render the modal.
// `token` guards against the user having since opened a different modal.
async function pullListingDetail(d, token, rerender) {
  let r; try { r = await api("/scrape/listing/detail?id=" + encodeURIComponent(d.id), { method: "POST" }); }
  catch { r = {}; }
  if (state.modalToken !== token) return;            // modal changed/closed — bail
  if (r.facts && Object.keys(r.facts).length) d.facts = r.facts;
  if (r.photo && !d.thumbnail_url) { d.thumbnail_url = r.photo; patchTiles(d.id, r.photo); dropCache("/listings/search"); }
  d._detailDone = true;
  rerender();
}
// On-demand: area context (flood / walk / schools / parks) for a listing; appends an
// "Area" section. Each row only appears if its source returned data (keyless: flood+parks).
async function pullListingContext(d, token, rerender) {
  if (d.lat == null || d.lng == null) return;
  let c; try {
    c = await cget(`/context?lat=${d.lat}&lng=${d.lng}&address=${encodeURIComponent(d.address || "")}`, 86400000);
  } catch { return; }
  if (state.modalToken !== token || !c) return;
  const rows = [];
  if (c.flood) rows.push(kv("Flood", esc(c.flood.label)));
  if (c.walk && c.walk.walk != null) rows.push(kv("Walk Score",
    `${c.walk.walk}${c.walk.transit != null ? ` · transit ${c.walk.transit}` : ""}${c.walk.bike != null ? ` · bike ${c.walk.bike}` : ""}`));
  if (c.schools && c.schools.length) rows.push(kv("Schools",
    c.schools.map(s => esc(s.name) + (s.rating ? ` (${s.rating})` : "")).join(", ")));
  if (c.parks && c.parks.length) rows.push(kv("Nearby parks", c.parks.slice(0, 5).map(p => esc(p.name)).join(", ")));
  if (!rows.length) return;
  d._area = rows.join("");
  rerender();
}
// Campground modal: live availability check + start/stop monitoring (recreation.gov).
function wireCampAvailability(id) {
  const startV = () => $("#cg-av-start").value, endV = () => $("#cg-av-end").value;
  const res = $("#cg-av-result");
  $("#cg-av-check").onclick = async () => {
    if (!startV() || !endV()) return;
    res.textContent = "Checking recreation.gov…";
    try {
      const d = await api(`/campgrounds/${encodeURIComponent(id)}/availability/live?start=${startV()}&end=${endV()}`);
      if (!d.available_count) { res.innerHTML = `No availability in that range (checked ${d.sites} sites).`; return; }
      res.innerHTML = `<b>${d.available_count} site-night(s) available</b> across ${d.available_nights.length} night(s):`
        + `<div class="list">` + d.available.slice(0, 80).map(a =>
          row(`${esc(a.loop || "")} #${esc(a.site || a.site_id)}`, "", esc(a.night))).join("") + `</div>`;
    } catch (e) { res.innerHTML = "❌ " + esc(e.message); }
  };
  $("#cg-av-watch").onclick = async () => {
    if (!startV() || !endV()) return;
    try {
      await api(`/campgrounds/${encodeURIComponent(id)}/watch`, { method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ start_date: startV(), end_date: endV(), enabled: true }) });
      res.innerHTML = `🔔 Monitoring <b>${esc(startV())} → ${esc(endV())}</b> — you'll get a push when a site opens up.`;
    } catch (e) { res.innerHTML = "❌ " + esc(e.message); }
  };
}

// ---------- app state ----------
const state = { home: null, mapCenter: null };

// ---------- tabs ----------
const maps = {};
let queueTimer = null;
function activateTab(b) {
  $$("#tabs button").forEach(x => x.classList.toggle("active", x === b));
  $$(".tab").forEach(t => t.classList.toggle("active", t.id === b.dataset.tab));
  const t = b.dataset.tab;
  if (t !== "mail" && mailState.timer) { clearInterval(mailState.timer); mailState.timer = null; }
  if (t !== "queue" && queueTimer) { clearInterval(queueTimer); queueTimer = null; }
  if (t === "map") initMap();
  if (t === "route") initRouteMap();
  if (t === "listings") loadListings();
  if (t === "camp") { loadCampgrounds(); }
  if (t === "events") loadEvents();
  if (t === "locations") loadLocations();
  if (t === "news") loadNews();
  if (t === "research") loadResearch();
  if (t === "invest") loadInvest();
  if (t === "neighborhoods") loadNeighborhoods();
  if (t === "explore") loadExplore();
  if (t === "queue") { loadQueue(); pollCaptcha(); if (queueTimer) clearInterval(queueTimer); queueTimer = setInterval(loadQueue, 4000); }
  if (t === "mail") loadMail();
  if (t === "automations") loadAutomations();
  if (t === "settings") { loadHome(); loadNotifs(); if (can("admin:secrets")) loadSecrets(); loadFeatures(); loadAbout(); loadAccount(); if (canAny("admin:users", "admin:tokens")) loadAdmin(); }
  if (t === "profile") loadProfile();
  if (t === "dashboard") loadDashboard();
  if (t && t.startsWith("page-")) renderPage(t.slice(5));   // dynamic registry pages
}
$$("#tabs button").forEach(b => b.onclick = () => activateTab(b));

// ---------- address autocomplete ----------
function attachAutocomplete(input, onPick) {
  const menu = input.parentElement.querySelector(".ac-menu");
  let timer = null, items = [];
  input.addEventListener("input", () => {
    clearTimeout(timer);
    const q = input.value.trim();
    if (q.length < 3) { menu.style.display = "none"; return; }
    timer = setTimeout(async () => {
      try {
        items = await api("/geocode/suggest?q=" + encodeURIComponent(q));
        menu.innerHTML = items.map((x, i) => `<div data-i="${i}">${esc(x.label)}</div>`).join("");
        menu.style.display = items.length ? "block" : "none";
      } catch { menu.style.display = "none"; }
    }, 280);
  });
  menu.addEventListener("click", (e) => {
    const d = e.target.closest("[data-i]"); if (!d) return;
    const x = items[+d.dataset.i];
    input.value = x.label; menu.style.display = "none";
    onPick(x);
  });
  input.addEventListener("blur", () => setTimeout(() => menu.style.display = "none", 200));
}

// ---------- health + version ----------
async function loadHealth() {
  try { const h = await api("/health"); const el = $("#health");
    el.textContent = "db: " + h.database; el.className = "pill " + (h.status === "ok" ? "ok" : "bad");
  } catch { $("#health").textContent = "offline"; $("#health").className = "pill bad"; }
}
async function loadVersion() {
  let v = {}; try { v = await fetch("/ui/version.json", { cache: "no-store" }).then(r => r.json()); } catch {}
  $("#version-badge").textContent = `UI ${v.ui || "?"} · app v${v.apk || "?"}`;
  window._ver = v;
}

// ---------- settings: home location ----------
async function loadHome() {
  try {
    const s = await api("/settings");
    state.home = s.home || null;
    $("#home-current").textContent = state.home
      ? `Current home: ${state.home.label} (${state.home.lat.toFixed(3)}, ${state.home.lng.toFixed(3)})`
      : "No home set — map will fall back to Boise.";
  } catch {}
}
$("#home-save").onclick = async () => {
  if (!state._homePick) return alert("Pick a home from the suggestions first");
  await api("/settings", { method: "PUT", headers: { "content-type": "application/json" },
    body: JSON.stringify({ key: "home", value: state._homePick }) });
  state.home = state._homePick; loadHome();
  alert("Home saved");
};
$("#test-push").onclick = async () => {
  try { await api("/notify", { method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ category: "system", title: "Scout test push 🧭", message: "Tap me — should open the Listings tab. " + new Date().toLocaleTimeString(),
      data: { link: "tab=listings" } }) });
    setTimeout(loadNotifs, 600);
  } catch (e) { alert(e.message); }
};
async function loadNotifs() {
  const ICON = { campground: "🏕️", listing: "🏠", captcha: "🤖", system: "🔔" };
  try {
    const ns = await api("/notifications?limit=20");
    $("#set-notifs").innerHTML = ns.length ? ns.map(n => {
      const lk = n.data && n.data.link;
      const title = `${ICON[n.category] || "🔔"} ${esc(n.title)}`;
      const t = lk ? `<span class="tile-title" onclick="location.hash='${esc(lk)}'">${title}</span>` : title;
      return row(t, esc(n.message || ""), esc(new Date(n.created_at).toLocaleString()));
    }).join("") : empty("No notifications yet.");
  } catch (e) { $("#set-notifs").innerHTML = empty(e.message); }
}
function loadAbout() {
  const v = window._ver || {};
  $("#about").innerHTML = `Backend: <code>${esc(location.origin)}</code><br>App APK: ` +
    link("/ui/" + (v.apk_file || "scout.apk"), "download v" + (v.apk || "?")) +
    `<br>UI build: ${esc(v.ui || "?")}`;
}
// ---------- integrations / API keys (write-only) ----------
function _secField(s, part, label, ph) {
  const isSet = part === "key" ? s.key_set : s.secret_set;
  const id = `sec-${esc(s.name)}-${part}`;
  return `<div class="sec-field">
    <label>${label} ${isSet ? '<span class="tag done">set</span>' : '<span class="tag">—</span>'}</label>
    <input type="password" id="${id}" placeholder="${ph}">
    <button class="ghost" onclick="Scout.saveSecret('${esc(s.name)}','${part}')">Save</button>
    ${isSet ? `<button class="ghost link-danger" onclick="Scout.clearSecret('${esc(s.name)}','${part}')">Clear</button>` : ""}
  </div>`;
}
async function loadSecrets() {
  let d; try { d = await api("/secrets"); } catch (e) { $("#secrets-list").innerHTML = empty(e.message); return; }
  $("#secrets-list").innerHTML = d.map(s => `<div class="sec-card">
    <div class="sec-head"><b>${esc(s.label || s.name)}</b>
      ${s.set ? '<span class="tag done">configured</span>' : '<span class="tag">not set</span>'}</div>
    ${s.note ? `<div class="sub">${esc(s.note)}</div>` : ""}
    ${s.url ? `<div class="sub"><a href="${esc(s.url)}" target="_blank" rel="noopener">${icon("pin")} Get an API key ↗</a></div>` : ""}
    ${_secField(s, "key", "API key / ID", "paste key or client ID…")}
    ${_secField(s, "secret", "Secret / token", "optional — paste secret/token…")}
  </div>`).join("");
}
// Settings sub-tabs: Integrations / Preferences / Notifications
$("#set-subtabs")?.addEventListener("click", (e) => {
  const b = e.target.closest("button[data-sub]"); if (!b) return;
  $$("#set-subtabs button").forEach(x => x.classList.toggle("active", x === b));
  document.querySelectorAll("#settings .subpanel").forEach(p => { p.hidden = (p.dataset.sub !== b.dataset.sub); });
  if (b.dataset.sub === "roles") loadRoles();
});
async function saveSecret(name, part = "key") {
  const v = ($(`#sec-${name}-${part}`)?.value || "").trim();
  if (!v) return alert("Paste a value first");
  try { await api("/secrets/" + encodeURIComponent(name), { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ value: v, part }) });
    loadSecrets(); } catch (e) { alert(e.message); }
}
async function clearSecret(name, part = "key") {
  if (!confirm(`Clear this ${part === "secret" ? "secret/token" : "key"}?`)) return;
  try { await api(`/secrets/${encodeURIComponent(name)}?part=${part}`, { method: "DELETE" }); loadSecrets(); } catch (e) { alert(e.message); }
}

// ---------- dashboard ----------
async function loadDashboard() {
  let d; try { d = await cget("/dashboard/summary", 120000); } catch (e) { $("#stat-cards").innerHTML = empty(e.message); return; }
  const c = d.counts || {};
  $("#stat-cards").innerHTML = [
    ["listings", c.listings], ["campgrounds", c.campgrounds], ["events", c.events],
    ["new listings (24h)", c.listings_24h], ["openings (7d)", c.openings_7d],
  ].map(([l, n]) => `<div class="card"><div class="n">${n ?? "—"}</div><div class="l">${l}</div></div>`).join("");
  // bar chart of listings by area
  const areas = d.listings_by_area || []; const max = Math.max(1, ...areas.map(a => a.n));
  $("#dash-chart").innerHTML = areas.map(a =>
    `<div class="bar-row"><div class="bar-label">${esc(a.area || "?")}</div>
     <div class="bar"><div class="bar-fill" style="width:${(a.n / max * 100).toFixed(0)}%"></div></div>
     <div class="bar-val">${a.n}</div></div>`).join("") || empty("No listings yet.");
  $("#dash-events").innerHTML = (d.upcoming_events || []).map(e =>
    tile("event", e.id, esc(e.title), `${esc(e.venue || "")} ${e.area ? "· " + esc(e.area) : ""}` +
      (e.starts_at ? " · " + new Date(e.starts_at).toLocaleDateString() : ""), e.url, "Event ↗", e.image)).join("") || empty("No upcoming events.");
  $("#dash-suggest").innerHTML = (d.suggestions_camp_near_event || []).map(s =>
    tile("campground", s.campground_id, `🏕️ ${s.campground}`, `near <b>${esc(s.event)}</b> · ${s.miles} mi`)).join("") || empty("No suggestions yet.");
  $("#dash-listings").innerHTML = (d.recent_listings || []).map(h =>
    `<div class="gcard"><div class="tile-title" data-mt="listing" data-mi="${esc(h.id)}" style="display:block">
       ${h.thumbnail_url ? `<img src="${esc(h.thumbnail_url)}">` : ""}
       <div class="gcard-body"><b>${fmtMoney(h.price)}</b><div class="sub">${h.beds||"?"}bd ${h.baths||"?"}ba · ${h.sqft||"?"}ft²</div>
       <div class="sub">${esc((h.address||"").split(",")[0])}</div></div></div>
     <div class="sub" style="padding:0 8px 8px">${h.url ? link(h.url, "Redfin ↗") : ""}</div></div>`).join("") || empty("No listings yet.");
  loadTrend();
  loadWeather();
}
async function loadWeather() {
  let lat = 43.6, lng = -116.2, where = "Boise";
  try {
    const s = await api("/settings");
    if (s.home && s.home.lat) { lat = s.home.lat; lng = s.home.lng; where = s.home.label || where; }
    else { const locs = await api("/locations"); if (locs[0] && locs[0].lat) { lat = locs[0].lat; lng = locs[0].lng; where = locs[0].label; } }
  } catch {}
  let w; try { w = await cget(`/weather?lat=${lat}&lng=${lng}`, 1800000); } catch { return; }
  const el = $("#dash-weather"); if (!el) return;
  if (!w || !w.current || w.current.temp == null) { el.innerHTML = ""; return; }
  const cur = w.current;
  el.innerHTML = `<div class="wx-cur"><span class="wx-e">${cur.emoji}</span>
      <span class="wx-t">${Math.round(cur.temp)}°</span>
      <span class="wx-l">${esc(cur.label)}<br><span class="hint">${esc((where || "").split(",")[0])}</span></span></div>`
    + (w.days || []).slice(0, 5).map(d => `<div class="wx-day">
        <div class="wx-dn">${new Date(d.date + "T12:00").toLocaleDateString(undefined, { weekday: "short" })}</div>
        <div class="wx-de">${d.emoji}</div>
        <div class="wx-hl">${Math.round(d.hi)}°<span>${Math.round(d.lo)}°</span></div>
        ${d.precip ? `<div class="wx-p">💧${d.precip}%</div>` : ""}</div>`).join("");
}
// ---------- Scout AI ----------
async function runAI() {
  const radius = +($("#ai-radius")?.value || 250);
  $("#ai-body").innerHTML = "🤔 Thinking… (looks at your listings, campgrounds, events + weather)";
  let d; try {
    d = await api("/ai/suggest", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ radius }) });
  } catch (e) { $("#ai-body").innerHTML = empty(e.message); return; }
  if (d.error === "no_key") {
    $("#ai-body").innerHTML = `<div class="hint">Add an <b>Anthropic</b> key in <span class="tile-title" onclick="document.querySelector('#tabs button[data-tab=&quot;settings&quot;]').click()">Settings → Integrations</span> to enable AI suggestions.</div>`;
    return;
  }
  if (d.error) { $("#ai-body").innerHTML = empty("AI unavailable: " + esc(d.detail || d.error)); return; }
  const hs = (d.hotspots || []).map(h => `<div class="ai-item"><b>${icon("pin")} ${esc(h.area)}</b><div class="sub">${esc(h.why)}</div></div>`).join("") || empty("—");
  const tr = (d.trips || []).map(t => `<div class="ai-item"><b>${icon("tent")} ${esc(t.title)}</b>
      <div class="sub">${esc([t.drive, t.campground, t.event, t.weather].filter(Boolean).join(" · "))}</div>
      ${t.why ? `<div class="sub">${esc(t.why)}</div>` : ""}</div>`).join("") || empty("—");
  $("#ai-body").innerHTML = `<div class="ai-cols">
      <div><div class="ai-sub">${icon("home")} Listing hotspots</div>${hs}</div>
      <div><div class="ai-sub">${icon("navigation")} Family weekend trips</div>${tr}</div></div>`;
}
$("#ai-go")?.addEventListener("click", runAI);
// Dashboard trend: SVG line chart of the selected metric over time.
function lineChart(series, W = 760) {
  if (!series || !series.length) return empty("No data yet.");
  const H = 230, P = 36, n = series.length;
  const vals = series.map(s => s.value), max = Math.max(1, ...vals);
  const x = i => P + i * (W - 2 * P) / (n - 1 || 1);
  const y = v => H - P - (v / max) * (H - 2 * P);
  const line = series.map((s, i) => `${x(i).toFixed(1)},${y(s.value).toFixed(1)}`).join(" ");
  const fill = `${x(0).toFixed(1)},${(H - P)} ${line} ${x(n - 1).toFixed(1)},${(H - P)}`;
  const lbl = i => series[i].day.slice(5);
  const g = [0, 0.5, 1].map(f => { const yy = (P + f * (H - 2 * P)).toFixed(0);
    return `<line x1="${P}" y1="${yy}" x2="${W - P}" y2="${yy}" class="tg"/><text x="${P - 6}" y="${+yy + 3}" class="tl" text-anchor="end">${Math.round(max * (1 - f))}</text>`; }).join("");
  return `<svg viewBox="0 0 ${W} ${H}" class="trend-svg">
    ${g}
    <polygon points="${fill}" fill="var(--accent)" opacity="0.13"/>
    <polyline points="${line}" fill="none" stroke="var(--accent)" stroke-width="2.5"/>
    <circle cx="${x(n - 1).toFixed(1)}" cy="${y(vals[n - 1]).toFixed(1)}" r="3.5" fill="var(--accent)"/>
    <text x="${P}" y="${H - 10}" class="tl">${lbl(0)}</text>
    <text x="${(W / 2).toFixed(0)}" y="${H - 10}" class="tl" text-anchor="middle">${lbl(Math.floor(n / 2))}</text>
    <text x="${W - P}" y="${H - 10}" class="tl" text-anchor="end">${lbl(n - 1)}</text>
  </svg>`;
}
async function loadTrend() {
  const metric = $("#trend-metric").value, days = $("#trend-days").value;
  $("#trend-chart").innerHTML = empty("Loading…");
  try {
    const d = await cget(`/dashboard/trends?metric=${metric}&days=${days}`, 300000);
    const last = d.series.length ? d.series[d.series.length - 1].value : "—";
    const W = Math.max(320, $("#trend-chart").clientWidth || 760);   // fill the dashboard width
    $("#trend-chart").innerHTML = `<div class="hint" style="margin-bottom:4px">latest: <b>${last}</b></div>` + lineChart(d.series, W);
  } catch (e) { $("#trend-chart").innerHTML = empty(e.message); }
}
$("#trend-metric")?.addEventListener("change", loadTrend);
$("#trend-days")?.addEventListener("change", loadTrend);
addEventListener("resize", () => { clearTimeout(window._trendRz); window._trendRz = setTimeout(() => {
  if ($("#dashboard")?.classList.contains("active") && $("#trend-chart")?.children.length) loadTrend(); }, 250); });

// ---------- listings ----------
function listingRow(h) {
  const sub = `<b>${fmtMoney(h.price)}</b> · ${h.beds||"?"}bd/${h.baths||"?"}ba · ${h.sqft||"?"}ft²${h.distance_m ? " · " + milesFromM(h.distance_m) : ""}`;
  const u = listingExtUrls(h.address);
  const extra = [u.zillow ? link(u.zillow, "Zillow ↗") : "", u.homes ? link(u.homes, "Homes.com ↗") : ""].filter(Boolean).join(" · ");
  return card("listing", h.id, (h.address || "").split(", ID")[0] || h.id, sub, h.url, "Redfin ↗", h.thumbnail_url, "🏠", extra, h.lat, h.lng);
}
function campSourceUrl(g) {
  const m = g.meta || {};
  if (m.website) return m.website;
  if (g.provider === "recreation_gov") return "https://www.recreation.gov/camping/campgrounds/" + g.id;
  if (String(g.id).startsWith("osm:")) return "https://www.openstreetmap.org/" + String(g.id).slice(4);
  return null;
}
async function loadListings(force) {
  const p = new URLSearchParams({ limit: "80", sort: "recent" });
  const v = id => $(id).value.trim();
  if (v("#l-q")) p.set("q", v("#l-q"));
  if (v("#l-beds")) p.set("min_beds", v("#l-beds"));
  if (v("#l-baths")) p.set("min_baths", v("#l-baths"));
  if (v("#l-sqmin")) p.set("min_sqft", v("#l-sqmin"));
  if (v("#l-sqmax")) p.set("max_sqft", v("#l-sqmax"));
  if (v("#l-pmin")) p.set("min_price", v("#l-pmin"));
  if (v("#l-pmax")) p.set("max_price", v("#l-pmax"));
  if (v("#l-listed")) p.set("listed_after", v("#l-listed"));
  if (v("#l-radius") && state.mapCenter) {
    p.set("lat", state.mapCenter.lat); p.set("lng", state.mapCenter.lng);
    p.set("radius_mi", v("#l-radius")); p.set("sort", "distance");
  }
  $("#l-list").innerHTML = empty("Loading…");
  try {
    const d = await cget("/listings/search?" + p.toString(), 300000, force);
    $("#l-count").textContent = `${d.length} listings`;
    $("#l-list").innerHTML = d.length ? d.map(listingRow).join("") : empty("No listings match.");
  } catch (e) { $("#l-list").innerHTML = empty(e.message); }
}
$("#l-go").onclick = () => loadListings(true);

// ---------- campgrounds ----------
const CAMP_ICON = { Federal: "🏔️", State: "🌲", Local: "🏞️", Private: "🏕️", Other: "⛺" };
async function loadCampgrounds(force) {
  const p = new URLSearchParams({ limit: "300" });
  const v = id => $(id).value.trim();
  if (v("#c-q")) p.set("q", v("#c-q"));
  if (v("#c-state")) p.set("state", v("#c-state"));
  if ($("#c-type").value) p.set("type", $("#c-type").value);
  if ($("#c-reservable").checked) p.set("reservable", "true");
  if ($("#c-avail").checked) p.set("available", "true");
  if (v("#c-start")) p.set("start_date", v("#c-start"));
  if (v("#c-end")) p.set("end_date", v("#c-end"));
  $("#c-list").innerHTML = empty("Loading…");
  try {
    const d = await cget("/campgrounds?" + p.toString(), 300000, force);
    $("#c-count").textContent = `${d.length} campgrounds`;
    renderCapped($("#c-list"), d, g =>
      card("campground", g.id, `${CAMP_ICON[g.type] || "⛺"} ${g.display_name || g.name}`,
        `${esc(g.type)}${(g.city || g.state) ? " · " + esc([g.city, g.state].filter(Boolean).join(", ")) : ""}${(g.watches||[]).length ? " · 🔔 watched" : ""}`,
        g.source_url, g.source_label, g.image, "🏕️", "", g.lat, g.lng), "No campgrounds match.");
  } catch (e) { $("#c-list").innerHTML = empty(e.message); }
}
$("#c-go").onclick = () => loadCampgrounds(true);
$("#c-search").onclick = async () => {
  const q = $("#c-add").value.trim(); if (!q) return;
  $("#c-results").innerHTML = "Searching…";
  try {
    const res = await api("/campgrounds/search?q=" + encodeURIComponent(q));
    $("#c-results").innerHTML = res.map(f => row(esc(f.name), "id " + esc(f.id),
      (can("camp:watch") ? `<button class="ghost" onclick='Scout.trackCg(${JSON.stringify(f).replace(/'/g,"&#39;")})'>Track</button>` : ""))).join("") || empty("No campgrounds found — try another name.");
  } catch (e) { $("#c-results").innerHTML = empty(e.message); }
};
async function trackCg(f) {
  const start = prompt("Watch start (YYYY-MM-DD)", new Date().toISOString().slice(0,10)); if (!start) return;
  const end = prompt("Watch end (YYYY-MM-DD)", start); if (!end) return;
  try { await api("/campgrounds/import", { method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ campground_id: f.id, name: f.name, lat: f.lat, lng: f.lng, start_date: start, end_date: end }) });
    alert("Tracking " + f.name); } catch (e) { alert(e.message); }
}
$("#c-poll").onclick = async () => { try { const r = await api("/campgrounds/poll", { method: "POST" });
  alert(`Polled ${r.watches} watch(es): ${r.newly_available} new openings`); } catch (e) { alert(e.message); } };

// ---------- events ----------
const ETYPE_ICON = { Music: "🎵", "Arts/Crafts": "🎨", Sporting: "🏅", "Food/Drink": "🍴", Family: "👨‍👩‍👧", "Festival/Market": "🎪", Other: "🎫" };
async function loadEvents(force) {
  const p = new URLSearchParams({ limit: "200" });
  const v = id => $(id).value.trim();
  if (v("#e-q")) p.set("q", v("#e-q"));
  if (v("#e-city")) p.set("city", v("#e-city"));
  if (v("#e-state")) p.set("state", v("#e-state"));
  if ($("#e-type").value) p.set("type", $("#e-type").value);
  if ($("#e-family").checked) p.set("family_friendly", "true");
  $("#e-list").innerHTML = empty("Loading…");
  try {
    const d = await cget("/events?" + p.toString(), 300000, force);
    $("#e-count").textContent = `${d.length} events`;
    renderCapped($("#e-list"), d, e => {
      const when = e.starts_at ? new Date(e.starts_at).toLocaleDateString() : "";
      return card("event", e.id, `${ETYPE_ICON[e.type] || "🎫"} ${e.title}`,
        `${esc(e.venue || "")} ${e.area ? "· " + esc(e.area) : ""} · ${esc(e.type)}${when ? " · " + when : ""}`,
        e.url, "Event ↗", e.image, "🎫", "", e.lat, e.lng);
    }, "No events match — add a city below.");
  } catch (e) { $("#e-list").innerHTML = empty(e.message); }
}
$("#e-go").onclick = () => loadEvents(true);
$("#ev-watch").onclick = async () => {
  const location = $("#ev-loc").value.trim(); if (!location) return alert("Enter a city");
  const months = parseInt($("#ev-months").value) || null;
  $("#ev-result").textContent = "Queuing…";
  try { const r = await api("/events/watch", { method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ location, months }) });
    $("#ev-result").textContent = `Pulling events for ${location}` + (r.expires_at ? ` until ${new Date(r.expires_at).toLocaleDateString()}` : " (ongoing)") + ". Results in a minute or two.";
  } catch (e) { $("#ev-result").textContent = e.message; }
};

// ---------- queue ----------
const KIND_LABEL = { realestate: "🏠 Real estate", photo_enrich: "📷 Photos",
  detail_enrich: "🏠 Listing details", campgrounds_osm: "🏕️ Campgrounds (OSM)",
  campgrounds_rec: "🏕️ Campgrounds (rec.gov)", campground_poll: "🏕️ Availability poll",
  geocode_campgrounds: "📍 Geocode camps", events: "🎫 Events",
  news_scan: "📰 News scan", research_watch: "🔬 Research watch",
  gallery_enrich: "🖼️ Photo galleries", queue_prune: "🧹 Queue cleanup" };
const _pj = (v) => { if (typeof v !== "string") return v; try { return JSON.parse(v); } catch { return null; } };
function fmtResult(kind, r) {
  r = _pj(r);
  if (!r || typeof r !== "object") return "";
  const n = (v) => v ?? 0;
  if (kind === "realestate") return `${n(r.new)} new · ${n(r.scraped)} scraped`;
  if (kind === "photo_enrich") return `${n(r.enriched)} photos · ${r.remaining_pending ?? "?"} left`;
  if (kind === "detail_enrich") return `${n(r.enriched)} enriched · ${r.remaining ?? "?"} left`;
  if (kind === "events") return `${n(r.new)} new · ${n(r.fetched)} found`;
  if (kind === "news_scan") return `${n(r.new)} new · ${n(r.areas)} area(s)`;
  if (kind === "research_watch") return `${n(r.events)} change(s) · ${n(r.items)} item(s)`;
  if (kind === "queue_prune") return `${n(r.pruned)} pruned · ${n(r.remaining)} left`;
  if (kind === "campgrounds_osm" || kind === "campgrounds_rec") return `${n(r.new)} new · ${n(r.fetched)} found`;
  if (kind === "campground_poll") return `${n(r.newly_available)} new opening(s) · ${n(r.watches)} watch(es)`;
  if (kind === "geocode_campgrounds") return `${n(r.geocoded)} geocoded · ${r.remaining ?? "?"} left`;
  // generic: summarise numeric fields, else "done"
  const nums = Object.entries(r).filter(([, v]) => typeof v === "number");
  return nums.length ? nums.slice(0, 3).map(([k, v]) => `${v} ${k}`).join(" · ") : "done";
}
function fmtWhen(s) { return s ? new Date(s).toLocaleString() : "—"; }
async function loadQueue() {
  try {
    const q = await api("/scrape/queue?limit=200");
    const s = q.summary || {};
    $("#q-summary").innerHTML = Object.entries(s).map(([k, v]) =>
      `<div class="card"><div class="n">${v}</div><div class="l">${esc(k)}</div></div>`).join("") || empty("Queue empty.");
    window._queue = q.jobs;
    // Focus on rows that need attention; hide the long tail of completed/recurring 'done'
    // rows behind a toggle. needs_approval / error / running / queued always stay visible.
    const showDone = $("#q-showdone") && $("#q-showdone").checked;
    const isDone = (j) => j.status === "done";
    const doneCount = q.jobs.filter(isDone).length;
    const shown = showDone ? q.jobs : q.jobs.filter(j => !isDone(j));
    const qrow = (j) => {
      const approve = j.status === "needs_approval" && can("queue:run")
        ? `<button class="ghost" onclick="event.stopPropagation();Scout.approveJob(${j.id})" style="margin-left:8px">Approve ▶</button>` : "";
      return `<div class="row qrow" data-id="${j.id}"><div class="row-main"><div>${esc(KIND_LABEL[j.kind] || j.kind)}${j.location ? " · " + esc(j.location) : ""}</div>
       <div class="sub">${j.result ? "✓ " + esc(fmtResult(j.kind, j.result)) : (j.last_error ? "⚠ " + esc(j.last_error.slice(0, 60)) : (j.status === "needs_approval" ? "🔐 approve to start (you'll solve a CAPTCHA)" : "waiting…"))}</div></div>
       <div class="right"><span class="tag ${j.status}">${esc(j.status)}</span>${approve}</div></div>`;
    };
    const banner = (!showDone && doneCount)
      ? `<div class="hint" style="margin-bottom:8px">${shown.length} active · ${doneCount} completed hidden — tick “Show completed” above to see them.</div>` : "";
    $("#q-list").innerHTML = banner + (shown.length ? shown.map(qrow).join("") : empty("Nothing active — all caught up."));
    $$(".qrow").forEach(r => r.onclick = () => showJob(r.dataset.id));
  } catch (e) { $("#q-list").innerHTML = empty(e.message); }
}
function showJob(id) {
  const j = (window._queue || []).find(x => String(x.id) === String(id)); if (!j) return;
  const d = $("#q-detail"); d.style.display = "block";
  const recur = j.recur_seconds ? `every ${j.recur_seconds / 3600} h` : "one-time";
  const result = _pj(j.result);
  const hasResult = result && typeof result === "object" && Object.keys(result).length;
  const summary = j.result ? fmtResult(j.kind, j.result) : "";
  d.innerHTML = `
    <div class="q-dhead"><b>${esc(KIND_LABEL[j.kind] || j.kind)}</b>${j.location ? " — " + esc(j.location) : ""}
      <span class="tag ${j.status}">${esc(j.status)}</span>
      <span class="q-close" onclick="document.getElementById('q-detail').style.display='none'" title="close">✕</span></div>
    <div class="kv">
      ${kv("Job ID", j.id)}${kv("Summary", summary ? esc(summary) : "—")}
      ${kv("Schedule", recur)}${kv("Attempts", j.attempts ?? 0)}${kv("Priority", j.priority)}
      ${kv("Next run", fmtWhen(j.not_before))}${kv("Last updated", fmtWhen(j.updated_at))}
      ${j.expires_at ? kv("Expires", fmtWhen(j.expires_at)) : ""}</div>
    ${j.last_error ? `<div class="q-log-label bad">Error log</div><pre class="q-log err">${esc(j.last_error)}</pre>` : ""}
    <div class="q-log-label">Result log${hasResult ? "" : " — none recorded yet"}</div>
    ${hasResult ? `<pre class="q-log">${esc(JSON.stringify(result, null, 2))}</pre>` : ""}`;
  d.scrollIntoView({ behavior: "smooth", block: "nearest" });
}
// ---------- theme ----------
function applyTheme(t) {
  document.body.classList.toggle("light", t === "light");
  try { localStorage.setItem("scout.theme", t); } catch {}   // outside the "scout:" cache namespace
  const sel = $("#theme-sel"); if (sel) sel.value = t;
}
$("#theme-btn").onclick = () => applyTheme(document.body.classList.contains("light") ? "dark" : "light");
$("#theme-sel")?.addEventListener("change", e => applyTheme(e.target.value));
$("#q-refresh").onclick = loadQueue;
$("#q-showdone")?.addEventListener("change", loadQueue);
$("#s-go").onclick = async () => {
  const location = $("#s-loc").value.trim();
  $("#s-result").textContent = "Queuing…";
  try {
    await api("/scrape/enqueue", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ kind: "realestate", location, params: { site: "redfin" } }) });
    $("#s-result").textContent = "Queued " + location; loadQueue();
  } catch (e) { $("#s-result").textContent = e.message; }
};
// ---------- locations ----------
const LOC_SRC = ["listings", "campgrounds", "events"];
async function loadLocations() {
  let d; try { d = await api("/locations"); } catch (e) { $("#loc-list").innerHTML = empty(e.message); return; }
  window._locs = d;
  $("#loc-list").innerHTML = d.length ? d.map(locCard).join("") : empty("No locations yet — add one above.");
}
function locCard(l) {
  const chips = LOC_SRC.map(s => `<span class="chip${(l.sources||[]).includes(s) ? " on" : ""}" onclick="Scout.locToggle(${l.id},'${s}')">${s}</span>`).join("");
  return `<div class="zcard"><div class="zcard-body">
    <div class="tile-title" style="cursor:default">${icon("pin")} ${esc(l.label)}${l.enabled ? "" : ' <span class="tag off">paused</span>'}</div>
    <div class="sub">within ${l.radius_mi} mi</div>
    <div class="loc-chips">${chips}</div>
    <div class="zcard-src"><a href="#" onclick="Scout.locEnable(${l.id},${l.enabled ? "false" : "true"});return false">${l.enabled ? "Pause" : "Resume"}</a>
      · <a href="#" class="link-danger" onclick="Scout.locRemove(${l.id});return false">Remove</a></div>
  </div></div>`;
}
async function _locPut(l) {
  await api("/locations/" + l.id, { method: "PUT", headers: { "content-type": "application/json" },
    body: JSON.stringify({ label: l.label, lat: l.lat, lng: l.lng, radius_mi: l.radius_mi, sources: l.sources, enabled: l.enabled }) });
  loadLocations();
}
async function locToggle(id, src) {
  const l = (window._locs || []).find(x => x.id === id); if (!l) return;
  const s = new Set(l.sources || []); s.has(src) ? s.delete(src) : s.add(src);
  await _locPut({ ...l, sources: [...s] });
}
async function locEnable(id, en) {
  const l = (window._locs || []).find(x => x.id === id); if (!l) return;
  await _locPut({ ...l, enabled: en });
}
async function locRemove(id) {
  if (!confirm("Remove this location? Its scrape jobs will stop.")) return;
  await api("/locations/" + id, { method: "DELETE" }); loadLocations();
}
$("#loc-go").onclick = async () => {
  const p = state._locPick;
  if (!p) return alert("Pick a place from the suggestions first");
  const sources = LOC_SRC.filter(s => $("#loc-s-" + s).checked);
  if (!sources.length) return alert("Pick at least one source");
  try {
    await api("/locations", { method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ label: p.label, lat: p.lat, lng: p.lng, radius_mi: +$("#loc-radius").value || 25, sources }) });
    state._locPick = null; $("#loc-add").value = ""; loadLocations();
  } catch (e) { alert(e.message); }
};
attachAutocomplete($("#loc-add"), x => state._locPick = x);
let captchaTimer = null;
let captchaShownFor = null;   // novnc_url of the challenge we already popped up for

function openCaptchaModal(url, msg) {
  const m = $("#captcha-modal"); if (!m) return;
  $("#cm-msg").textContent = msg || "";
  const f = $("#cm-frame");
  if (f.src !== url) f.src = url;
  m.hidden = false;
}
function closeCaptchaModal() {
  const m = $("#captcha-modal"); if (!m || m.hidden) return;
  m.hidden = true;
  $("#cm-frame").src = "about:blank";   // stop the VNC socket when not visible
}
async function pollCaptcha() {
  if (!can("queue:run")) return;   // only roles that can run scrapes are asked to solve CAPTCHAs
  try {
    const c = await api("/realestate/captcha");
    const pending = !!c.pending;
    $("#captcha-banner").style.display = pending ? "block" : "none";
    $("#novnc-wrap").style.display = pending ? "block" : "none";
    $("#novnc-hint").style.display = pending ? "none" : "block";
    if (pending) {
      $("#captcha-msg").textContent = c.message || "solve the challenge";
      $("#captcha-open").href = c.novnc_url || "#";
      if (c.novnc_url && $("#novnc").src !== c.novnc_url) $("#novnc").src = c.novnc_url;
      // Interrupt with the challenge itself — but only once per challenge, so
      // dismissing with "Later" isn't undone by the next poll.
      if (c.novnc_url && captchaShownFor !== c.novnc_url) {
        captchaShownFor = c.novnc_url;
        openCaptchaModal(c.novnc_url, c.message);
      }
    } else {
      captchaShownFor = null;
      closeCaptchaModal();     // solved elsewhere (or expired) → get out of the way
    }
  } catch {}
  clearTimeout(captchaTimer);
  // Poll app-wide, not just on the Queue tab. A CAPTCHA blocks scraping no matter
  // which tab you're on, the banner is global markup, and the solve window is only
  // ~15 min — previously you had to be sitting on Queue to ever find out.
  // Faster cadence on Queue (where the embedded noVNC viewer lives).
  captchaTimer = setTimeout(pollCaptcha, $("#queue").classList.contains("active") ? 5000 : 15000);
}

// ---------- map ----------
function emojiIcon(emoji) {
  return L.divIcon({ className: "emoji-marker", html: `<div>${emoji}</div>`, iconSize: [26, 26], iconAnchor: [13, 13] });
}
function initMap() {
  if (maps.main) { setTimeout(() => maps.main.invalidateSize(), 50); return; }
  const m = L.map("leaflet-map").setView([43.6, -116.35], 10);
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19, attribution: "© OpenStreetMap" }).addTo(m);
  L.control.scale({ imperial: true, metric: false, position: "bottomleft", maxWidth: 160 }).addTo(m);
  maps.main = m;
  // heat layer added first so it renders BENEATH the marker/cluster layers
  maps.layers = { heat: L.layerGroup().addTo(m), re: L.layerGroup().addTo(m), camp: L.layerGroup().addTo(m), events: L.layerGroup().addTo(m) };
  attachAutocomplete($("#map-loc"), (x) => centerMap(x.lat, x.lng));
  $("#map-here").onclick = useMyLocation;
  $("#ws-btn").onclick = () => wsToggle();
  $("#ws-exit").onclick = () => wsToggle(false);
  $("#map-q").addEventListener("change", refreshMap);
  // viewport-driven: any pan/zoom reloads dots for the new visible area (debounced).
  m.on("moveend", () => { clearTimeout(maps._mt); maps._mt = setTimeout(refreshMap, 250); });
  ["lyr-re", "lyr-camp", "lyr-events"].forEach(id => $("#" + id).addEventListener("change", () => { renderMapFilters(); refreshMap(); }));
  $("#lyr-heat").addEventListener("change", () => { if ($("#lyr-heat").checked && !$("#lyr-re").checked) { $("#lyr-re").checked = true; renderMapFilters(); } refreshMap(); });
  renderMapFilters();
  // center-on-me button, on the map
  const CenterCtl = L.Control.extend({ options: { position: "topleft" },
    onAdd() { const b = L.DomUtil.create("a", "leaflet-bar map-center-btn");
      b.href = "#"; b.innerHTML = "◎"; b.title = "Center on my location";
      L.DomEvent.on(b, "click", L.DomEvent.stop).on(b, "click", useMyLocation); return b; } });
  m.addControl(new CenterCtl());
  // default center: home (web) — phone uses GPS once tracking gets a fix
  if (state.home) centerMap(state.home.lat, state.home.lng);
  else refreshMap();
  startLocationTracking(m);
}
// Center the map on a point at a ~`miles`-wide view. The moveend handler then
// loads the dots for whatever is visible (no radius — purely the viewport).
function centerMap(lat, lng, miles = 10) {
  state.mapCenter = { lat, lng };
  maps.main.fitBounds(L.latLng(lat, lng).toBounds(miles * 1609.34));
}
// "📍 Map" shortcut from a list tile: switch to the Map tab, ensure the right layer
// is on, and zoom in on the place (moveend then loads the dots for that view).
function showOnMap(lat, lng, type, id) {
  if (lat == null || lng == null) return;
  const lyr = { listing: "lyr-re", campground: "lyr-camp", event: "lyr-events" }[type];
  state.mapSel = { id, lat, lng, type };          // housePin highlights the match
  document.querySelector('#tabs button[data-tab="map"]').click();
  setTimeout(() => {
    if (lyr) { const cb = $("#" + lyr); if (cb && !cb.checked) { cb.checked = true; renderMapFilters(); } }
    centerMap(lat, lng, 1.5);                      // close enough to drop out of clustering
    selectOnMap(lat, lng, type, id);
  }, 140);
}
// Persistent highlight ring + popup so you can see which marker the link refers to.
function selectOnMap(lat, lng, type, id) {
  if (maps.sel) maps.main.removeLayer(maps.sel);
  maps.sel = L.marker([lat, lng], { zIndexOffset: 3000, interactive: true,
      icon: L.divIcon({ className: "", html: '<div class="sel-ring"></div>', iconSize: [42, 42], iconAnchor: [21, 21] }) })
    .addTo(maps.main)
    .bindPopup(`<button onclick="Scout.openModal('${type}','${esc(id)}')">View details</button>`)
    .openPopup();
}
// "You are here" blue dot. Its own marker (not in the cleared layers).
function setMe(m, lat, lng) {
  state.me = { lat, lng };
  if (!maps.me) {
    maps.me = L.marker([lat, lng], { interactive: false, zIndexOffset: 1000,
      icon: L.divIcon({ className: "", html: '<div class="me-dot"></div>', iconSize: [18, 18], iconAnchor: [9, 9] }) }).addTo(m);
  } else maps.me.setLatLng([lat, lng]);
}
// Native GPS bridge fallback (works in the APK even if the WebView geo prompt isn't handled).
function nativeGeo() {
  try {
    const s = window.ScoutNative && window.ScoutNative.geo && window.ScoutNative.geo();
    if (!s) return null;
    const o = JSON.parse(s); const lat = o.lat ?? o.latitude, lng = o.lng ?? o.longitude;
    return (lat != null && lng != null) ? { lat: +lat, lng: +lng } : null;
  } catch { return null; }
}
function startLocationTracking(m) {
  let first = true;
  const onFix = (lat, lng) => {
    setMe(m, lat, lng);
    if (first) { first = false; centerMap(lat, lng); }  // center + zoom to radius on first fix
  };
  const ng = nativeGeo(); if (ng) onFix(ng.lat, ng.lng);          // instant dot in the app
  if (navigator.geolocation) {
    navigator.geolocation.watchPosition(
      pos => onFix(pos.coords.latitude, pos.coords.longitude),     // live updates as you move
      () => {}, { enableHighAccuracy: true, maximumAge: 10000, timeout: 8000 });
  }
}
function useMyLocation() {
  if (state.me) { setMe(maps.main, state.me.lat, state.me.lng); centerMap(state.me.lat, state.me.lng); }
  const ng = nativeGeo(); if (ng) { setMe(maps.main, ng.lat, ng.lng); centerMap(ng.lat, ng.lng); }
  navigator.geolocation?.getCurrentPosition(pos => {
    setMe(maps.main, pos.coords.latitude, pos.coords.longitude);
    centerMap(pos.coords.latitude, pos.coords.longitude);
  }, () => { if (!state.me) alert("Location unavailable — check app/browser location permission"); }, { enableHighAccuracy: true, timeout: 8000 });
}
function renderMapFilters() {
  // snapshot current per-layer filter values so toggling a layer doesn't wipe them
  state.mf = state.mf || {};
  $("#map-filters").querySelectorAll("input,select").forEach(el => {
    state.mf[el.id] = el.type === "checkbox" ? el.checked : el.value;
  });
  const parts = [];
  if ($("#lyr-re").checked) parts.push(`<div class="mf"><b>${icon("home")}</b>
    <label>Beds≥<input id="mf-beds" type="number" style="width:3em"></label>
    <label>Baths≥<input id="mf-baths" type="number" step="0.5" style="width:3em"></label>
    <label>$<input id="mf-pmin" type="number" placeholder="min" style="width:5.5em"></label>
    <label>–<input id="mf-pmax" type="number" placeholder="max" style="width:5.5em"></label>
    <label>Listed after<input id="mf-listed" type="date"></label></div>`);
  if ($("#lyr-camp").checked) parts.push(`<div class="mf"><b>${icon("tent")}</b>
    <label>Type<select id="mf-ctype"><option value="">any</option><option>Federal</option><option>State</option><option>Local</option><option>Private</option><option>Other</option></select></label>
    <label><input type="checkbox" id="mf-creserve"> reservable</label>
    <label><input type="checkbox" id="mf-cavail"> available</label>
    <label>From<input id="mf-cfrom" type="date"></label><label>To<input id="mf-cto" type="date"></label></div>`);
  if ($("#lyr-events").checked) parts.push(`<div class="mf"><b>${icon("ticket")}</b>
    <label>Type<select id="mf-etype"><option value="">any</option><option>Music</option><option>Arts/Crafts</option><option>Sporting</option><option>Food/Drink</option><option>Family</option><option>Festival/Market</option></select></label>
    <label><input type="checkbox" id="mf-efam"> family</label>
    <label>From<input id="mf-efrom" type="date"></label><label>To<input id="mf-eto" type="date"></label></div>`);
  $("#map-filters").innerHTML = parts.join("");
  // restore previously-entered values + rewire change handlers
  $("#map-filters").querySelectorAll("input,select").forEach(el => {
    if (el.id in state.mf) { if (el.type === "checkbox") el.checked = state.mf[el.id]; else el.value = state.mf[el.id]; }
    el.addEventListener("change", refreshMap);
  });
}
// AI switch: dynamically-rendered AI buttons check this (static ones use data-feature).
const aiOn = () => window._features?.ai !== false;
const _mv = id => (document.getElementById(id)?.value || "").trim();
const _mc = id => !!document.getElementById(id)?.checked;

const _rgba = (hex, a) => { const n = parseInt(hex.slice(1), 16); return `rgba(${(n>>16)&255},${(n>>8)&255},${n&255},${a})`; };
// Cluster only when zoomed out past ~3000 ft on the scale legend; below that, show
// individual markers (house icons + prices). 3000 ft / ~100 px ≈ 9.14 m/px.
const CLUSTER_MPP = 3000 * 0.3048 / 100;
const metersPerPixel = (lat, z) => 156543.03392 * Math.cos(lat * Math.PI / 180) / Math.pow(2, z);
const HOUSE_PATH = "M12 3 2 11h3v9h6v-6h2v6h6v-9h3z";
const houseSvg = (color) => `<svg width="20" height="20" viewBox="0 0 24 24"><path d="${HOUSE_PATH}" fill="${color}" stroke="#fff" stroke-width="1.4" stroke-linejoin="round"/></svg>`;
const fmtMoneyShort = (n) => n == null ? "" : n >= 1e6 ? "$" + (n / 1e6).toFixed(n >= 1e7 ? 0 : 1) + "M"
  : n >= 1e3 ? "$" + Math.round(n / 1e3) + "K" : "$" + n;
// Fixed-size, translucent count bubble (size no longer scales with count).
function clusterIcon(count, color) {
  const txt = count > 999 ? (count / 1000).toFixed(1) + "k" : count;
  return L.divIcon({ className: "cluster",
    html: `<div class="cluster-dot" style="background:${_rgba(color, .85)}">${txt}</div>`,
    iconSize: [26, 26], iconAnchor: [13, 13] });
}
// Natural (distance-based) clustering: a point joins the nearest cluster within R px,
// else starts a new one — organic, not grid-aligned. Clusters draw faint spokes from
// each member to the bubble (capped, so big clusters stay readable). Singletons render
// via buildOne at their true location.
function clusterPoints(pts, z, R) {
  const m = maps.main, cl = [], R2 = R * R;
  for (const p of pts) {
    const px = m.project([p.lat, p.lng], z);
    let best = null, bd = R2;
    for (const c of cl) { const dx = c.x - px.x, dy = c.y - px.y, d = dx * dx + dy * dy; if (d < bd) { bd = d; best = c; } }
    if (best) { best.pts.push(p); best.sx += px.x; best.sy += px.y; best.x = best.sx / best.pts.length; best.y = best.sy / best.pts.length; }
    else cl.push({ pts: [p], x: px.x, y: px.y, sx: px.x, sy: px.y });
  }
  return cl;
}
function renderClusters(list, layer, color, buildOne, R = 55, lw = 1.4, lo = 0.55) {
  const m = maps.main, z = m.getZoom();
  for (const c of clusterPoints(list, z, R)) {
    if (c.pts.length === 1) { buildOne(c.pts[0]).addTo(layer); continue; }
    const lat = c.pts.reduce((s, p) => s + p.lat, 0) / c.pts.length;
    const lng = c.pts.reduce((s, p) => s + p.lng, 0) / c.pts.length;
    // spokes from the bubble out to each member (cap so huge clusters stay readable)
    for (const p of c.pts.slice(0, 80))
      L.polyline([[lat, lng], [p.lat, p.lng]], { color, weight: lw, opacity: lo, interactive: false }).addTo(layer);
    L.marker([lat, lng], { icon: clusterIcon(c.pts.length, color), zIndexOffset: 1000 })
      .on("click", () => m.flyToBounds(L.latLngBounds(c.pts.map(p => [p.lat, p.lng])).pad(0.3), { maxZoom: 16 }))
      .addTo(layer);
  }
}
// A listing: small blue house icon (gold if open house), with the price below when
// zoomed in. Highlighted with a ring when it's the map-link selection.
function housePin(h, showPrice) {
  const color = h.is_open_house ? "#f1c40f" : "#2d6cdf";
  const sel = state.mapSel && state.mapSel.id === h.id ? " sel" : "";
  const price = showPrice && h.price ? `<div class="hp-price">${fmtMoneyShort(h.price)}</div>` : "";
  return L.marker([h.lat, h.lng], { icon: L.divIcon({ className: "",
      html: `<div class="house-pin${sel}">${houseSvg(color)}${price}</div>`,
      iconSize: [60, 44], iconAnchor: [30, 16] }) })
    .bindPopup(`${thumb(h.thumbnail_url,200,120)}<b>${esc(h.address||h.id)}</b><br>${fmtMoney(h.price)} · ${h.beds||"?"}bd/${h.baths||"?"}ba<br>${popupActions("listing", h.id, h.url, "Redfin ↗")}`);
}
const campMarker = (g) => L.marker([g.lat, g.lng], { icon: emojiIcon(CAMP_ICON[g.type] || "⛺") })
  .bindPopup(`${thumb(g.image,200,120)}<b>${esc(g.display_name || g.name)}</b><br>${esc(g.type)}${(g.city||g.state)?" · "+esc([g.city,g.state].filter(Boolean).join(", ")):""}<br>${popupActions("campground", g.id, g.source_url, g.source_label)}`);
const evMarker = (e) => L.marker([e.lat, e.lng], { icon: emojiIcon(ETYPE_ICON[e.type] || "🎫") })
  .bindPopup(`${thumb(e.image,200,120)}<b>${esc(e.title)}</b><br>${esc(e.venue||"")}<br>${e.starts_at?esc(new Date(e.starts_at).toLocaleString()):""}<br>${popupActions("event", e.id, e.url, "Event ↗")}`);

// Price heatmap: translucent circles weighted/coloured by price percentile blend into
// hotspots. No external lib — circleMarkers sit in the overlay pane, under the house pins.
function _heatColor(t) { return `hsl(${Math.round(225 * (1 - t))}, 85%, 55%)`; }   // blue→red
function renderPriceHeat(re, layer) {
  const pts = re.filter(h => h.price > 0 && h.lat != null);
  if (pts.length < 2) return;
  const sorted = pts.map(h => h.price).sort((a, b) => a - b);
  const pct = (q) => sorted[Math.min(sorted.length - 1, Math.max(0, Math.floor(q * (sorted.length - 1))))];
  const lo = pct(0.05), hi = pct(0.95), span = Math.max(1, hi - lo);
  const z = maps.main.getZoom();
  const radius = z >= 14 ? 26 : z >= 12 ? 20 : z >= 10 ? 15 : 11;
  for (const h of pts) {
    const t = Math.max(0, Math.min(1, (h.price - lo) / span));
    L.circleMarker([h.lat, h.lng], { radius, stroke: false,
      fillColor: _heatColor(t), fillOpacity: 0.28, interactive: false }).addTo(layer);
  }
}
function updateHeatLegend(re) {
  const on = $("#lyr-heat") && $("#lyr-heat").checked && re.some(h => h.price > 0);
  let el = $("#heat-legend");
  if (!on) { if (el) el.remove(); return; }
  const sorted = re.filter(h => h.price > 0).map(h => h.price).sort((a, b) => a - b);
  const lo = sorted[Math.floor(0.05 * (sorted.length - 1))], hi = sorted[Math.floor(0.95 * (sorted.length - 1))];
  if (!el) {
    el = document.createElement("div"); el.id = "heat-legend"; el.className = "heat-legend";
    ($("#leaflet-map") || document.body).appendChild(el);
  }
  el.innerHTML = `<span>${fmtMoneyShort(lo)}</span><i class="heat-bar"></i><span>${fmtMoneyShort(hi)}</span>`;
}

async function refreshMap() {
  const m = maps.main;
  const b = m.getBounds(), c = b.getCenter();
  state.mapCenter = { lat: c.lat, lng: c.lng };
  const L1 = maps.layers; L1.re.clearLayers(); L1.camp.clearLayers(); L1.events.clearLayers(); L1.heat.clearLayers();
  const q = $("#map-q").value.trim();
  const inView = (o) => o && o.lat != null && b.contains([o.lat, o.lng]);
  const re = [], camp = [], ev = [];
  if ($("#lyr-re").checked) {
    // pull only what's inside the current viewport (with a tiny margin)
    const bb = b.pad(0.1);
    let p = `/listings/search?south=${bb.getSouth()}&west=${bb.getWest()}&north=${bb.getNorth()}&east=${bb.getEast()}&limit=3000`;
    if (q) p += "&q=" + encodeURIComponent(q);
    if (_mv("mf-beds")) p += "&min_beds=" + _mv("mf-beds");
    if (_mv("mf-baths")) p += "&min_baths=" + _mv("mf-baths");
    if (_mv("mf-pmin")) p += "&min_price=" + _mv("mf-pmin");
    if (_mv("mf-pmax")) p += "&max_price=" + _mv("mf-pmax");
    if (_mv("mf-listed")) p += "&listed_after=" + _mv("mf-listed");
    try { (await cget(p, 120000)).forEach(h => re.push({ ...h, _k: "re" })); } catch {}
  }
  if ($("#lyr-camp").checked) {
    let cp = "/campgrounds?limit=4000";
    if (_mv("mf-ctype")) cp += "&type=" + encodeURIComponent(_mv("mf-ctype"));
    if (_mc("mf-creserve")) cp += "&reservable=true";
    if (_mc("mf-cavail")) cp += "&available=true";
    if (_mv("mf-cfrom")) cp += "&start_date=" + _mv("mf-cfrom");
    if (_mv("mf-cto")) cp += "&end_date=" + _mv("mf-cto");
    if (q) cp += "&q=" + encodeURIComponent(q);
    try { (await cget(cp, 1800000)).forEach(g => { if (inView(g)) camp.push({ ...g, _k: "camp" }); }); } catch {}
  }
  if ($("#lyr-events").checked) {
    let ep = "/events?limit=1000";
    if (_mv("mf-etype")) ep += "&type=" + encodeURIComponent(_mv("mf-etype"));
    if (_mc("mf-efam")) ep += "&family_friendly=true";
    if (_mv("mf-efrom")) ep += "&date_from=" + _mv("mf-efrom");
    if (_mv("mf-eto")) ep += "&date_to=" + _mv("mf-eto");
    if (q) ep += "&q=" + encodeURIComponent(q);
    try { (await cget(ep, 600000)).forEach(e => { if (inView(e)) ev.push({ ...e, _k: "ev" }); }); } catch {}
  }
  // Graduated clustering by the scale legend (≈ metersPerPixel × 328 ft):
  //   ≥ 1 mi  → always cluster, loose radius (the big natural clusters)
  //   1 mi–500 ft → cluster ONLY where markers would actually overlap (tight radius)
  //   < 500 ft → never cluster (all individual)
  // Lines get bolder as you zoom in; prices show at < 1 mi.
  const legendFt = metersPerPixel(c.lat, m.getZoom()) * 100 / 0.3048;
  const R = legendFt >= 5280 ? 55 : legendFt >= 500 ? 30 : 0;
  const showPrice = legendFt < 5280;
  const lw = legendFt >= 10560 ? 1.4 : legendFt >= 5280 ? 1.8 : 2.2;
  const lo = legendFt >= 10560 ? 0.5 : legendFt >= 5280 ? 0.65 : 0.8;
  if (R) {
    renderClusters(re, L1.re, "#4f8cff", h => housePin(h, showPrice), R, lw, lo);
    renderClusters(camp, L1.camp, "#2e9e5b", campMarker, R, lw, lo);
    renderClusters(ev, L1.events, "#b07cd6", evMarker, R, lw, lo);
  } else {
    re.forEach(h => housePin(h, true).addTo(L1.re));     // house + price when zoomed all the way in
    camp.forEach(g => campMarker(g).addTo(L1.camp));
    ev.forEach(e => evMarker(e).addTo(L1.events));
  }
  if ($("#lyr-heat").checked) renderPriceHeat(re, L1.heat);
  updateHeatLegend(re);
  state.lastRe = re;                     // Window Shop reads the freshest filtered set
  if (ws.on) wsRender();
  // list on the side, nearest to the center of the view first
  const items = [...re, ...camp, ...ev];
  items.forEach(it => it._d = dist(c, it));
  items.sort((a, b) => a._d - b._d);
  const wMi = dist({ lat: c.lat, lng: b.getWest() }, { lat: c.lat, lng: b.getEast() }) / 1609.34;
  $("#map-count").textContent = `${items.length} in view · ~${wMi < 10 ? wMi.toFixed(1) : Math.round(wMi)} mi across`;
  $("#map-list").innerHTML = items.slice(0, 80).map(it => {
    if (it._k === "re") return card("listing", it.id, (it.address||"").split(", ID")[0] || it.id,
      `<b>${fmtMoney(it.price)}</b> · ${it.beds||"?"}bd · ${milesFromM(it._d)}`, it.url, "Redfin ↗", it.thumbnail_url, "🏠");
    if (it._k === "camp") return card("campground", it.id, `${CAMP_ICON[it.type]||"⛺"} ${it.display_name || it.name}`,
      `${esc(it.type)}${(it.city||it.state)?" · "+esc([it.city,it.state].filter(Boolean).join(", ")):""} · ${milesFromM(it._d)}`, it.source_url, it.source_label, it.image, "🏕️");
    return card("event", it.id, `${ETYPE_ICON[it.type]||"🎫"} ${it.title}`,
      `${esc(it.venue||"")} · ${milesFromM(it._d)}`, it.url, "Event ↗", it.image, "🎫");
  }).join("") || empty("Nothing in view — pan, zoom out, or search.");
}
// Map marker popup actions: "Details" (opens the same modal as the tabs) + source link.
function popupActions(type, id, sourceUrl, sourceLabel) {
  return `<button onclick="Scout.openModal('${type}','${esc(id)}')">Details</button>`
    + (sourceUrl ? " " + link(sourceUrl, sourceLabel) : "");
}
function dist(a, b) { // meters, haversine-ish
  const R = 6371000, toR = x => x * Math.PI / 180;
  const dLat = toR(b.lat - a.lat), dLng = toR(b.lng - a.lng);
  const s = Math.sin(dLat/2)**2 + Math.cos(toR(a.lat)) * Math.cos(toR(b.lat)) * Math.sin(dLng/2)**2;
  return 2 * R * Math.asin(Math.sqrt(s));
}

// ---------- route ----------
function initRouteMap() {
  if (maps.route) { setTimeout(() => maps.route.invalidateSize(), 50); return; }
  const m = L.map("route-map").setView([43.58, -116.38], 10);
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19, attribution: "© OpenStreetMap" }).addTo(m);
  maps.route = m;
  maps.routeLine = L.layerGroup().addTo(m);
  maps.routeStops = L.layerGroup().addTo(m);
  maps.routeCands = L.layerGroup().addTo(m);
  attachAutocomplete($("#r-origin"), x => state._origin = x);
  attachAutocomplete($("#r-dest"), x => state._dest = x);
  // open zoomed (~10 mi) on the user's location
  const here = state.me || nativeGeo() || (state.home ? { lat: state.home.lat, lng: state.home.lng } : null);
  if (here) m.setView([here.lat, here.lng], 11);
  navigator.geolocation?.getCurrentPosition(p => m.setView([p.coords.latitude, p.coords.longitude], 11), () => {}, { timeout: 6000 });
}
// Road routing via the public OSRM demo server (free, no key). Returns the
// road-following geometry + drive distance/duration, or null (we fall back to a
// dashed direct line). Valhalla self-hosted is the production swap (per the brief).
async function osrmRoute(coords) {
  if (coords.length < 2) return null;
  const s = coords.map(c => `${c[1]},${c[0]}`).join(";");
  try {
    const j = await (await fetch(`https://router.project-osrm.org/route/v1/driving/${s}?overview=full&geometries=geojson`)).json();
    if (j.code === "Ok") return j.routes[0];
  } catch {}
  return null;
}
function projT(o, d, p) {  // projection param along origin->dest, for ordering
  const dx = d.lng - o.lng, dy = d.lat - o.lat, seg = dx*dx + dy*dy || 1;
  return ((p.lng - o.lng) * dx + (p.lat - o.lat) * dy) / seg;
}
$("#r-go").onclick = async () => {
  initRouteMap();
  if (!state._origin || !state._dest) return alert("Pick origin & destination from the address suggestions");
  const body = {
    origin: { lat: state._origin.lat, lng: state._origin.lng },
    destination: { lat: state._dest.lat, lng: state._dest.lng },
    mode: "relay", randomness: parseFloat($("#r-rand").value) || 0,
    max_stops: parseInt($("#r-max").value) || 8,
    corridor_m: (parseFloat($("#r-corridor").value) || 1.5) * 1609.34,
    filters: { min_beds: parseInt($("#r-beds").value) || null, open_house_only: $("#r-oh").checked, max_price: parseInt($("#r-price").value) || null },
  };
  $("#r-summary").textContent = "Planning…";
  try {
    const it = await api("/route/most-houses", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
    state.route = { o: it.origin, d: it.destination, byId: {} };
    [...it.stops, ...it.candidates].forEach(s => { state.route.byId[s.id] = s; });
    state.selectedIds = new Set(it.stops.map(s => s.id));
    const tb = parseInt($("#r-time").value) || 0;
    if (tb) await fitToTime(tb); else await renderRoute();
  } catch (e) { $("#r-summary").textContent = e.message; }
};
function orderedSelected() {
  const { o, d } = state.route;
  return [...state.selectedIds].map(id => state.route.byId[id]).filter(Boolean)
    .sort((a, b) => projT(o, d, a) - projT(o, d, b));
}
async function renderRoute() {
  const { o, d } = state.route;
  maps.routeLine.clearLayers(); maps.routeStops.clearLayers(); maps.routeCands.clearLayers();
  const sel = orderedSelected();
  const coords = [[o.lat, o.lng], ...sel.map(s => [s.lat, s.lng]), [d.lat, d.lng]];
  $("#r-summary").textContent = "Routing…";
  const route = await osrmRoute(coords);
  if (route) {
    L.geoJSON(route.geometry, { style: { color: "#4f8cff", weight: 4, opacity: .8 } }).addTo(maps.routeLine);
    $("#r-summary").innerHTML = `<b>${sel.length} stops</b> · ${(route.distance/1609.34).toFixed(1)} mi · ~${Math.round(route.duration/60)} min drive`;
  } else {
    L.polyline(coords, { color: "#4f8cff", weight: 3, opacity: .5, dashArray: "6" }).addTo(maps.routeLine);
    $("#r-summary").innerHTML = `<b>${sel.length} stops</b> · road routing unavailable — direct lines`;
  }
  L.marker([o.lat, o.lng]).bindPopup("Origin").addTo(maps.routeStops);
  L.marker([d.lat, d.lng]).bindPopup("Destination").addTo(maps.routeStops);
  sel.forEach((s, i) => L.circleMarker([s.lat, s.lng], { radius: 10, color: "#f1c40f", fillColor: "#f1c40f", fillOpacity: .95 })
    .bindTooltip(String(i + 1), { permanent: true, direction: "center" })
    .bindPopup(`<b>${esc(s.address || s.id)}</b><br>${fmtMoney(s.price)}<br><button onclick="Scout.removeStop('${esc(s.id)}')">− remove stop</button>`)
    .addTo(maps.routeStops));
  Object.values(state.route.byId).filter(s => !state.selectedIds.has(s.id)).forEach(s =>
    L.circleMarker([s.lat, s.lng], { radius: 5, color: "#9fb0cc", fillColor: "#9fb0cc", fillOpacity: .6 })
      .bindTooltip(`${esc((s.address || s.id).split(",")[0])} · ${fmtMoney(s.price)}`)
      .bindPopup(`<b>${esc(s.address || s.id)}</b><br>${fmtMoney(s.price)}<br><button onclick="Scout.addStop('${esc(s.id)}')">+ add stop</button>`)
      .addTo(maps.routeCands));
  maps.route.fitBounds(L.latLngBounds(coords).pad(0.15));
  $("#r-stops").innerHTML = sel.map((s, i) => row(`#${i + 1} ${esc((s.address || s.id).split(", ID")[0])}`,
    `${fmtMoney(s.price)}${s.url ? " · " + link(s.url, "Redfin ↗") : ""}`,
    `<button class="ghost" onclick="Scout.removeStop('${esc(s.id)}')">remove</button>`)).join("");
}
function addStop(id) { state.selectedIds.add(id); renderRoute(); }
function removeStop(id) { state.selectedIds.delete(id); renderRoute(); }
async function fitToTime(budgetMin) {
  const { o, d } = state.route;
  $("#r-summary").textContent = "Fitting to your time budget…";
  state.selectedIds = new Set();
  const pool = Object.values(state.route.byId).sort((a, b) => b.score - a.score);
  for (const cand of pool) {
    state.selectedIds.add(cand.id);
    const sel = orderedSelected();
    const route = await osrmRoute([[o.lat, o.lng], ...sel.map(s => [s.lat, s.lng]), [d.lat, d.lng]]);
    if (route && route.duration / 60 > budgetMin) { state.selectedIds.delete(cand.id); break; }
  }
  await renderRoute();
}

// ---------- boot ----------
// Deep-link routing: a notification tap (native or web) sets location.hash, e.g.
// "#tab=listings&q=Meridian%2C%20ID" or "#modal=campground:232041".
function routeHash() {
  const raw = location.hash.replace(/^#/, ""); if (!raw) return;
  const p = new URLSearchParams(raw);
  const modal = p.get("modal");
  if (modal) { const i = modal.indexOf(":"); if (i > 0) openModal(modal.slice(0, i), modal.slice(i + 1)); return; }
  const tab = p.get("tab"); if (!tab) return;
  document.querySelector(`#tabs button[data-tab="${tab}"]`)?.click();
  setTimeout(() => {
    if (tab === "listings") {
      if (p.get("q")) $("#l-q").value = p.get("q");
      if (p.get("listed_after")) $("#l-listed").value = p.get("listed_after");
      loadListings(true);
    } else if (tab === "events") {
      if (p.get("q")) $("#e-q").value = p.get("q"); loadEvents(true);
    } else if (tab === "camp") {
      if (p.get("q")) $("#c-q").value = p.get("q");
      if (p.get("reservable")) $("#c-reservable").checked = true; loadCampgrounds(true);
    }
  }, 60);
}
window.addEventListener("hashchange", routeHash);

async function approveJob(id) {
  if (!confirm("Approve this CAPTCHA scrape? It will start and you'll solve the challenge in the live browser below.")) return;
  try { await api("/scrape/approve/" + id, { method: "POST" }); loadQueue(); pollCaptcha(); } catch (e) { alert(e.message); }
}
// ---------- News ----------
async function loadNews() {
  const scan = $("#news-scan"); if (scan) scan.onclick = newsScan;
  const sel = $("#news-area");
  let data;
  try { data = await api("/news" + (sel && sel.value ? "?area=" + encodeURIComponent(sel.value) : "")); }
  catch (e) { $("#news-list").innerHTML = empty(e.message); return; }
  if (sel) {
    const cur = sel.value;
    sel.innerHTML = `<option value="">All areas</option>` + (data.areas || []).map(a => `<option ${a === cur ? "selected" : ""}>${esc(a)}</option>`).join("");
    sel.onchange = loadNews;
  }
  const items = data.items || [];
  $("#news-list").className = items.length ? "cards-grid" : "list";
  $("#news-list").innerHTML = items.length ? items.map(newsTile).join("")
    : empty("No news yet — add areas in Locations, then “Scan now”.");
}
const NEWS_CAT = {
  policy: "🏛️ Policy", development: "🏗️ Development", market: "📈 Market",
  infrastructure: "🛣️ Infrastructure", community: "🏘️ Community",
};
function newsTile(n) {
  const cat = (n.category || "community").toLowerCase();
  const when = n.published ? fmtWhen(n.published).split(",")[0] : "";
  const thumb = n.image_url
    ? `<div class="news-thumb" style="background-image:url('${esc(n.image_url)}')"></div>`
    : `<div class="news-thumb cat-${esc(cat)}"><span>${(NEWS_CAT[cat] || "📰").split(" ")[0]}</span></div>`;
  const badge = n.category ? `<span class="news-cat cat-${esc(cat)}">${esc(NEWS_CAT[cat] || cat)}</span>` : "";
  return `<a class="news-tile" href="${esc(n.url)}" target="_blank" rel="noopener noreferrer">
    ${thumb}
    <div class="news-tile-body">
      <div class="news-tile-top">${badge}${n.area ? `<span class="news-area">${esc(n.area)}</span>` : ""}</div>
      <div class="news-tile-title">${esc(n.title)}</div>
      ${n.summary && n.ai ? `<div class="news-tile-sum">${esc(n.summary)}</div>` : ""}
      <div class="news-tile-meta">${esc(n.source || "")}${when ? " · " + esc(when) : ""}</div>
    </div></a>`;
}
async function newsScan() {
  const btn = $("#news-scan"); if (btn) { btn.disabled = true; btn.textContent = "Scanning…"; }
  try { const r = await api("/news/scan", { method: "POST" }); if (btn) btn.textContent = `+${r.new} new`; }
  catch (e) { alert(e.message); }
  finally { setTimeout(() => { if (btn) { btn.disabled = false; btn.textContent = "Scan now"; } }, 1500); loadNews(); }
}

// ---------- Research (feasibility tracker) ----------
const RES_NOTIFY = [["price", "Price change"], ["status", "Status change"], ["new_in_area", "New nearby listings"], ["delisted", "Delisted"], ["news", "Matching news"]];
const RES_ICON = { price: "💲", status: "🔁", new_listing: "🆕", delisted: "❌", news: "📰" };

async function loadResearch() {
  const add = $("#research-add"); if (add) add.onclick = () => toggleResearchForm();
  $("#research-detail").style.display = "none";
  let data; try { data = await api("/research"); } catch (e) { $("#research-list").innerHTML = empty(e.message); return; }
  const items = data.items || [];
  $("#research-list").innerHTML = items.length ? items.map(researchCard).join("")
    : empty("No research yet — click “New research” to track a property.");
  $$("#research-list .research-card").forEach(el => el.onclick = () => openResearch(el.dataset.id));
}
function researchCard(it) {
  const link = it.listing_id
    ? `<span class="tag">${esc(it.listing_status || "linked")}${it.listing_price ? " · " + fmtMoney(it.listing_price) : ""}</span>`
    : `<span class="hint">no listing linked</span>`;
  const badge = it.unseen ? `<span class="nav-badge">${it.unseen}</span>` : "";
  return `<div class="row research-card" data-id="${it.id}"><div class="row-main">
    <div><b>${esc(it.title)}</b> ${badge}</div>
    <div class="sub">${esc(it.area || "")}${it.address ? " · " + esc(it.address) : ""}</div></div>
    <div class="right">${link}</div></div>`;
}
async function openResearch(id) {
  let it; try { it = await api("/research/" + id); } catch (e) { alert(e.message); return; }
  api("/research/" + id + "/seen", { method: "POST" }).catch(() => {});
  const d = $("#research-detail"); d.style.display = "block";
  const ev = (it.events || []).map(e =>
    `<div class="sub"><span>${RES_ICON[e.kind] || "•"}</span> ${esc(e.summary)} <span class="hint">${fmtWhen(e.created_at)}</span></div>`).join("")
    || `<div class="hint">No changes detected yet.</div>`;
  const lst = it.listing
    ? `<b>${esc(it.listing.address || it.listing.id)}</b> — ${esc(it.listing.status || "")} ${it.listing.price ? fmtMoney(it.listing.price) : ""}
        ${can("research:edit") ? `<button class="ghost" onclick="Scout.researchLink(${it.id}, null)">Unlink</button>` : ""}`
    : (can("research:edit") ? `<div class="ac-wrap"><input id="res-link-q" placeholder="search an address to link a listing…" autocomplete="off"><div class="ac-menu"></div></div>` : `<span class="hint">No listing linked.</span>`);
  d.innerHTML = `<div class="q-dhead"><b>${esc(it.title)}</b> <span class="hint">${esc(it.area || "")}</span>
      <span class="q-close" onclick="document.getElementById('research-detail').style.display='none'" title="close">✕</span></div>
    <div class="kv">${kv("Address", esc(it.address || "—"))}${kv("Watch radius", (it.radius_mi || 10) + " mi")}${kv("Keywords", esc((it.keywords || []).join(", ") || "—"))}</div>
    <div class="q-log-label">Linked listing</div><div class="sub">${lst}</div>
    <div class="q-log-label">Feasibility notes</div><pre class="q-log">${esc(it.notes || "(none)")}</pre>
    <div class="q-log-label">Activity</div>${ev}
    <div style="margin-top:10px;display:flex;gap:8px">
      ${can("research:edit") ? `<button class="ghost" onclick="Scout.researchRun(${it.id})">Run watch now</button>` : ""}
      ${can("research:delete") ? `<button class="ghost" onclick="Scout.researchDelete(${it.id})">Delete</button>` : ""}</div>`;
  const q = $("#res-link-q"); if (q) attachListingLink(q, it.id);
  d.scrollIntoView({ behavior: "smooth", block: "nearest" });
}
function attachListingLink(input, itemId) {
  const menu = input.parentElement.querySelector(".ac-menu");
  let timer = null, items = [];
  input.addEventListener("input", () => {
    clearTimeout(timer);
    const q = input.value.trim();
    if (q.length < 3) { menu.style.display = "none"; return; }
    timer = setTimeout(async () => {
      try {
        items = (await api("/research/search?q=" + encodeURIComponent(q))).results || [];
        menu.innerHTML = items.map((x, i) =>
          `<div data-i="${i}">${esc(x.address || x.id)} <span class="hint">${x.price ? fmtMoney(x.price) : ""} ${esc(x.status || "")}</span></div>`).join("");
        menu.style.display = items.length ? "block" : "none";
      } catch { menu.style.display = "none"; }
    }, 280);
  });
  menu.addEventListener("click", (e) => {
    const d = e.target.closest("[data-i]"); if (!d) return;
    menu.style.display = "none"; researchLink(itemId, items[+d.dataset.i].id);
  });
}
function toggleResearchForm(show) {
  const f = $("#research-form");
  const vis = show ?? (f.style.display === "none");
  f.style.display = vis ? "block" : "none";
  if (!vis) return;
  f.innerHTML = `
    <div class="form-grid">
      <label>Title<input id="rf-title" placeholder="Donnelly lot — feasibility"></label>
      <label>Area<input id="rf-area" placeholder="Donnelly, ID (near Tamarack)"></label>
      <label>Address<input id="rf-address" placeholder="optional street address"></label>
      <label>Watch radius (mi)<input id="rf-radius" type="number" value="10" min="1"></label>
      <label>News keywords<input id="rf-keywords" placeholder="Tamarack, Valley County"></label>
    </div>
    <label class="hint" style="display:block;margin-bottom:4px">Feasibility notes</label>
    <textarea id="rf-notes" rows="5" style="width:100%" placeholder="paste your feasibility report…"></textarea>
    <div class="filters" style="margin-top:8px">${RES_NOTIFY.map(([k, l]) => `<label><input type="checkbox" class="rf-nf" value="${k}" checked> ${l}</label>`).join("")}</div>
    <div style="margin-top:8px;display:flex;gap:8px"><button id="rf-save">Save research</button><button id="rf-cancel" class="ghost">Cancel</button></div>`;
  $("#rf-cancel").onclick = () => toggleResearchForm(false);
  $("#rf-save").onclick = saveResearch;
}
async function saveResearch() {
  const notify = {}; $$(".rf-nf").forEach(c => notify[c.value] = c.checked);
  const body = {
    title: $("#rf-title").value.trim(),
    area: $("#rf-area").value.trim() || null,
    address: $("#rf-address").value.trim() || null,
    radius_mi: +($("#rf-radius").value || 10),
    keywords: $("#rf-keywords").value.split(",").map(s => s.trim()).filter(Boolean),
    notes: $("#rf-notes").value.trim() || null,
    notify,
  };
  if (!body.title) { alert("Title is required"); return; }
  try { await api("/research", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) }); }
  catch (e) { alert(e.message); return; }
  toggleResearchForm(false); loadResearch();
}
async function researchLink(id, listingId) {
  try { await api("/research/" + id + "/link", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ listing_id: listingId }) }); }
  catch (e) { alert(e.message); return; }
  openResearch(id); loadResearch();
}
async function researchRun(id) {
  try { const r = await api("/research/" + id + "/run", { method: "POST" }); alert(`Watch ran — ${r.events} change(s) found.`); }
  catch (e) { alert(e.message); return; }
  openResearch(id); loadResearch();
}
async function researchDelete(id) {
  if (!confirm("Delete this research item?")) return;
  try { await api("/research/" + id, { method: "DELETE" }); } catch (e) { alert(e.message); return; }
  $("#research-detail").style.display = "none"; loadResearch();
}

function toast(msg) {
  let t = $("#scout-toast");
  if (!t) { t = document.createElement("div"); t.id = "scout-toast"; document.body.appendChild(t); }
  t.textContent = msg; t.classList.add("show");
  clearTimeout(toast._t); toast._t = setTimeout(() => t.classList.remove("show"), 2200);
}
// Link a listing (from its detail modal) to a research item — pick existing or create new.
async function linkToResearch(listingId) {
  let det = {}; try { det = await api("/listings/detail?id=" + encodeURIComponent(listingId)); } catch {}
  const address = det.address || listingId;
  let data; try { data = await api("/research"); } catch (e) { alert(e.message); return; }
  const items = data.items || [];
  const box = document.createElement("div");
  box.className = "lrp";
  box.innerHTML = `<div class="lrp-inner">
    <div class="q-dhead"><b>Link to research</b><span class="q-close" title="close">✕</span></div>
    <div class="sub" style="margin-bottom:10px">${esc(address)}</div>
    <div class="list">${items.map(it =>
      `<button class="row lrp-item" data-id="${it.id}"><div class="row-main"><div><b>${esc(it.title)}</b></div>
        <div class="sub">${esc(it.area || "")}</div></div>
        <div class="right">${it.listing_id === listingId ? "✓ linked" : "link →"}</div></button>`).join("")
      || `<div class="hint">No research items yet.</div>`}</div>
    <button class="ghost lrp-new" style="margin-top:10px;width:100%">＋ New research from this listing</button></div>`;
  document.body.appendChild(box);
  const close = () => box.remove();
  box.querySelector(".q-close").onclick = close;
  box.addEventListener("click", e => { if (e.target === box) close(); });
  box.querySelectorAll(".lrp-item").forEach(b => b.onclick = async () => {
    try { await api("/research/" + b.dataset.id + "/link", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ listing_id: listingId }) }); close(); toast("Linked to research ✓"); }
    catch (err) { alert(err.message); }
  });
  box.querySelector(".lrp-new").onclick = async () => {
    try {
      await api("/research", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ title: address, address, listing_id: listingId }) });
      close(); toast("Created research ✓");
    } catch (err) { alert(err.message); }
  };
}

// ---------- Window Shop (drive-by browsing) ----------
// Fullscreen mode: map follows your GPS at ~500 ft, the 4 nearest listings that
// pass the current map filters tile a 2x2 grid below and wear red pins. Tapping a
// tile or red pin expands a detail card (photo swipe via the lazy gallery endpoint).
const ws = { on: false, ids: "", timer: null, houses: [], pi: 0 };
function wsToggle(on) {
  ws.on = on ?? !ws.on;
  document.body.classList.toggle("ws-on", ws.on);
  $("#ws-panel").hidden = !ws.on;
  setTimeout(() => maps.main && maps.main.invalidateSize(), 80);
  if (ws.on) {
    if (!maps.layers.ws) maps.layers.ws = L.layerGroup().addTo(maps.main);
    if (!$("#lyr-re").checked) { $("#lyr-re").checked = true; renderMapFilters(); }
    const g = nativeGeo(); if (g) state.me = g;
    const p = state.me || state.mapCenter;
    if (p) maps.main.setView([p.lat, p.lng], 16);   // scale legend ≈ 500 ft
    ws.timer = setInterval(wsTick, 2500);
    wsTick(); refreshMap();
    try { document.documentElement.requestFullscreen?.(); } catch {}
  } else {
    clearInterval(ws.timer); ws.timer = null; ws.ids = "";
    maps.layers.ws?.clearLayers();
    $("#ws-detail").hidden = true;
    try { document.exitFullscreen?.(); } catch {}
    refreshMap();
  }
}
// Reference point: live GPS when we have it, else wherever the map is centered
// (so Window Shop still works pre-fix / with GPS off — pan to browse).
function wsRefPoint() {
  if (state.me) return state.me;
  const c = maps.main && maps.main.getCenter();
  return c ? { lat: c.lat, lng: c.lng } : null;
}
function wsTick() {
  if (!ws.on) return;
  const g = nativeGeo(); if (g) state.me = g;        // APK: poll native GPS while driving
  const p = state.me;
  if (p) {                                           // GPS-follow only with a real fix
    if (maps.me) maps.me.setLatLng([p.lat, p.lng]);
    const c = maps.main.getCenter();
    if (dist(c, p) > 25) maps.main.setView([p.lat, p.lng], Math.max(maps.main.getZoom(), 16));
  }
  wsRender();                                        // moveend → refreshMap refreshes lastRe
}
function wsRender() {
  const p = wsRefPoint(); if (!p || !ws.on) return;
  const houses = (state.lastRe || []).filter(h => h.lat != null)
    .map(h => ({ ...h, _d: dist(p, h) })).sort((a, b) => a._d - b._d).slice(0, 4);
  maps.layers.ws.clearLayers();                      // red pins for the tiled four
  houses.forEach(h => L.marker([h.lat, h.lng], { zIndexOffset: 4000, icon: L.divIcon({ className: "",
      html: `<div class="house-pin">${houseSvg("#e5484d")}<div class="hp-price">${fmtMoneyShort(h.price)}</div></div>`,
      iconSize: [60, 44], iconAnchor: [30, 16] }) })
    .on("click", () => wsExpand(h.id)).addTo(maps.layers.ws));
  const ids = houses.map(h => h.id).join(",");
  if (ids !== ws.ids) {                              // re-tile only when the set changes
    ws.ids = ids;
    $("#ws-grid").innerHTML = houses.map(h => `
      <div class="ws-tile" onclick="Scout.wsExpand('${esc(h.id)}')">
        ${h.thumbnail_url ? `<div class="ws-img" style="background-image:url('${esc(h.thumbnail_url)}')"></div>`
                          : `<div class="ws-img ws-noimg">🏠</div>`}
        <div class="ws-cap"><b>${fmtMoney(h.price)}</b><span>${h.beds || "?"}bd ${h.baths || "?"}ba${h.sqft ? " · " + (+h.sqft).toLocaleString() + "ft²" : ""}</span>
          <span class="ws-addr">${esc((h.address || h.id).split(",")[0])}</span><span class="ws-dist">${milesFromM(h._d)}</span></div>
      </div>`).join("")
      || `<div class="hint ws-empty">${state.me ? "" : "Waiting for a GPS fix — showing the map center meanwhile.<br>"}No listings match the map filters near here — drive on, pan the map, or loosen the filters.</div>`;
  }
  ws.houses = houses;
}
async function wsExpand(id) {
  const d = $("#ws-detail"); d.hidden = false;
  d.innerHTML = `<div class="ws-dcard"><div class="hint" style="margin:auto">Loading…</div></div>`;
  d.onclick = (e) => { if (e.target === d) wsBack(); };          // tap outside → back
  let det = {}; try { det = await api("/listings/detail?id=" + encodeURIComponent(id)); } catch {}
  let photos = [det.thumbnail_url].filter(Boolean);
  ws.pi = 0;
  const f = det.facts || {};
  const render = () => {
    d.innerHTML = `<div class="ws-dcard">
      <button class="ws-back" onclick="Scout.wsBack()">‹ Back</button>
      <div class="ws-photo" id="ws-photo" style="background-image:url('${esc(photos[ws.pi] || "")}')">
        ${photos.length > 1 ? `<button class="ws-nav ws-prev">‹</button><button class="ws-nav ws-next">›</button>
        <div class="ws-dots">${photos.map((_, i) => `<i class="${i === ws.pi ? "on" : ""}"></i>`).join("")}</div>` : ""}
      </div>
      <div class="ws-dinfo">
        <div class="m-price">${fmtMoney(det.price)}</div>
        <div class="m-addr">${esc(det.address || id)}</div>
        <div class="stat-strip">${det.beds ?? "?"} bd · ${det.baths ?? "?"} ba · ${det.sqft ? (+det.sqft).toLocaleString() + " ft²" : "? ft²"}${f.lot_size ? " · " + esc(f.lot_size) + " lot" : ""}${f.year_built ? " · built " + f.year_built : ""}</div>
        <div class="modal-actions">${det.url ? `<a class="btn ghost" target="_blank" href="${esc(det.url)}">Redfin ↗</a>` : ""}
          <button class="ghost" onclick="Scout.openModal('listing','${esc(id)}')">Full details</button>
          ${can("research:edit") ? `<button class="ghost" onclick="Scout.linkToResearch('${esc(id)}')">🔬 Research</button>` : ""}</div>
      </div></div>`;
    const ph = $("#ws-photo");
    let x0 = null;
    ph.addEventListener("touchstart", e => x0 = e.touches[0].clientX, { passive: true });
    ph.addEventListener("touchend", e => {
      if (x0 == null) return;
      const dx = e.changedTouches[0].clientX - x0; x0 = null;
      if (Math.abs(dx) > 40 && photos.length > 1) { ws.pi = (ws.pi + (dx < 0 ? 1 : -1) + photos.length) % photos.length; render(); }
    }, { passive: true });
    d.querySelector(".ws-prev")?.addEventListener("click", e => { e.stopPropagation(); ws.pi = (ws.pi - 1 + photos.length) % photos.length; render(); });
    d.querySelector(".ws-next")?.addEventListener("click", e => { e.stopPropagation(); ws.pi = (ws.pi + 1) % photos.length; render(); });
  };
  render();
  try {                                              // lazy full gallery (cached server-side)
    const g = await api("/listings/gallery?id=" + encodeURIComponent(id));
    if (!d.hidden && g.photos && g.photos.length > photos.length) { photos = g.photos; ws.pi = 0; render(); }
  } catch {}
}
function wsBack() { $("#ws-detail").hidden = true; }
document.addEventListener("keydown", e => { if (e.key === "Escape" && ws.on) { $("#ws-detail").hidden ? wsToggle(false) : wsBack(); } });

window.Scout = { trackCg, addStop, removeStop, openModal, showOnMap, locToggle, locEnable, locRemove, saveSecret, clearSecret, approveJob, toggleFeature, listingTake, researchLink, researchRun, researchDelete, linkToResearch, wsExpand, wsBack };
applyTheme(localStorage.getItem("scout.theme") || localStorage.getItem("scout:theme") || "dark");
if (location.hash) setTimeout(routeHash, 300);

// ---------- feature flags ----------
async function applyFeatures() {
  let f; try { f = await api("/features"); } catch { return; }
  window._features = f;
  document.querySelectorAll("[data-feature]").forEach(btn => {
    const on = f[btn.dataset.feature] !== false;
    btn.style.display = on ? "" : "none";
    const sec = document.getElementById(btn.dataset.tab);
    if (sec && !on) sec.classList.remove("active");
  });
  applyAccess();
}
async function loadFeatures() {
  let f; try { f = await api("/features"); } catch (e) { $("#features-list").innerHTML = empty(e.message); return; }
  const LABELS = { invest: "Invest (flip/value finder)", neighborhoods: "Neighborhoods (where to live)", explore: "Explore (family adventures)",
    ai: "AI features (Claude) — dashboard suggestions, AI take, mail summarise/reply, news curation. Uses your Anthropic key (costs money)." };
  $("#features-list").innerHTML = Object.keys(LABELS).map(k =>
    `<div class="row"><div class="row-main"><div><b>${esc(LABELS[k])}</b></div></div>
      <div class="right"><label class="hint"><input type="checkbox" ${f[k] !== false ? "checked" : ""} ${can("settings:edit") ? "" : "disabled"} onchange="Scout.toggleFeature('${k}', this.checked)"> ${f[k] !== false ? "on" : "off"}</label></div></div>`).join("");
}
async function toggleFeature(k, on) {
  try { await api("/features", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ [k]: on }) });
    await applyFeatures(); loadFeatures(); } catch (e) { alert(e.message); }
}
// stub loaders (J3–J5 fill these); safe placeholders for now
function _stub(id, msg) { const el = $(id); if (el && !el.dataset.done) el.innerHTML = `<div class="hint">${msg}</div>`; }
function loadInvest() { if (typeof _loadInvest === "function") return _loadInvest(); _stub("#invest-list", "Building the flip/value ranker…"); }
function loadNeighborhoods() { if (typeof _loadNeigh === "function") return _loadNeigh(); _stub("#neigh-list", "Building neighborhood scoring…"); }
function loadExplore() { if (typeof _loadExplore === "function") return _loadExplore(); _stub("#explore-list", "Building the adventure planner…"); }

// ── J3 Invest: transparent flip/value ranker ───────────────────────────────
function _invScoreClass(s) { return s >= 50 ? "hot" : s >= 30 ? "warm" : "cool"; }
function _invCard(d) {
  const stat = [d.beds != null ? `${d.beds} bd` : "", d.baths != null ? `${d.baths} ba` : "",
    d.sqft ? `${(+d.sqft).toLocaleString()} sqft` : "", d.ppsf ? `$${d.ppsf}/sqft` : ""]
    .filter(Boolean).join('<span class="dot">·</span>');
  const chips = (d.signals || []).map(s => `<span class="inv-sig">${esc(s)}</span>`).join("");
  const src = d.url ? link(d.url, "Redfin ↗") : "";
  return `<div class="zcard">
    <div class="zcard-img" data-mt="listing" data-mi="${esc(d.id)}">
      <span class="inv-score ${_invScoreClass(d.score)}">${d.score}</span>
      ${d.thumbnail_url ? `<img loading="lazy" src="${esc(d.thumbnail_url)}" alt="">` : `<div class="zcard-noimg">🏠</div>`}
    </div>
    <div class="zcard-body">
      <div class="tile-title" data-mt="listing" data-mi="${esc(d.id)}">${fmtMoney(d.price)}</div>
      <div class="sub">${esc(d.address || "")}</div>
      <div class="sub" style="color:var(--muted)">${stat}</div>
      <div class="inv-sigs">${chips}</div>
      ${src ? `<div class="zcard-src">${src}</div>` : ""}
    </div>
  </div>`;
}
async function _loadInvest() {
  const wrap = $("#invest-list");
  wrap.innerHTML = `<div class="hint">Ranking deals…</div>`;
  const area = ($("#inv-area").value || "").trim();
  try {
    const rows = await api(`/invest?limit=40${area ? "&area=" + encodeURIComponent(area) : ""}`);
    if (!rows.length) { wrap.innerHTML = empty("No active listings to rank yet."); return; }
    wrap.dataset.done = "1";
    wrap.innerHTML = rows.map(_invCard).join("");
  } catch (e) { wrap.innerHTML = empty(e.message); }
}
$("#inv-go").onclick = _loadInvest;
$("#inv-area").addEventListener("keydown", e => { if (e.key === "Enter") _loadInvest(); });

// ── J4 Neighborhoods: where-to-live area scoring ───────────────────────────
function _neighRow(d) {
  const chips = (d.signals || []).map(s => `<span class="inv-sig">${esc(s)}</span>`).join("");
  const med = d.median_price ? fmtMoney(d.median_price) : "—";
  const map = (d.lat != null && d.lng != null)
    ? `<a href="#" onclick="Scout.showOnMap(${d.lat},${d.lng},'listing','');return false">${icon("pin")} Map</a>` : "";
  return `<div class="neigh-row">
    <span class="inv-score ${_invScoreClass(d.score)}" style="position:static">${d.score}</span>
    <div class="neigh-main">
      <div class="neigh-head"><b>${esc(d.area)}</b><span class="sub"> · median ${med}${d.median_ppsf ? ` · $${d.median_ppsf}/sqft` : ""}</span>${map ? ` · ${map}` : ""}</div>
      <div class="inv-sigs">${chips}</div>
    </div>
  </div>`;
}
async function _loadNeigh() {
  const wrap = $("#neigh-list");
  if (wrap.dataset.done) return;
  wrap.innerHTML = `<div class="hint">Scoring neighborhoods (fetching amenity data on first load — a few seconds)…</div>`;
  try {
    const rows = await api("/neighborhoods?limit=20");
    if (!rows.length) { wrap.innerHTML = empty("No areas to score yet."); return; }
    const nk = rows[0].needs_keys || {};
    const note = (nk.census || nk.walkscore)
      ? `<div class="hint" style="margin-bottom:10px">Add ${[nk.census ? "a Census" : "", nk.walkscore ? "a Walk Score" : ""].filter(Boolean).join(" + ")} key in Settings to fold in ${[nk.census ? "family/age demographics" : "", nk.walkscore ? "walk scores" : ""].filter(Boolean).join(" and ")}.</div>` : "";
    wrap.dataset.done = "1";
    wrap.innerHTML = note + rows.map(_neighRow).join("");
  } catch (e) { wrap.innerHTML = empty(e.message); }
}

// ── J5 Explore: cross-domain family-adventure planner ──────────────────────
function _expSection(title, emoji, bodyHtml) {
  if (!bodyHtml) return "";
  return `<div class="exp-sec"><h3>${emoji} ${esc(title)}</h3>${bodyHtml}</div>`;
}
function _expChips(arr) { return (arr || []).map(s => `<span class="inv-sig">${esc(s)}</span>`).join(""); }
function _expRow(title, sub, chips, mapPt) {
  const map = mapPt ? ` · <a href="#" onclick="Scout.showOnMap(${mapPt[0]},${mapPt[1]},'campground','');return false">${icon("pin")} Map</a>` : "";
  return `<div class="exp-row"><div class="exp-row-main"><b>${esc(title)}</b>${sub ? ` <span class="sub">${sub}</span>` : ""}${map}</div>${chips ? `<div class="inv-sigs">${chips}</div>` : ""}</div>`;
}
async function _loadExplore() {
  const wrap = $("#explore-list");
  const radius = $("#exp-radius") ? $("#exp-radius").value : 250;
  const c = state.home || { lat: 43.61, lng: -116.20 };
  wrap.innerHTML = `<div class="hint">Planning adventures within ${radius} mi (fetching trails + weather on first load)…</div>`;
  try {
    const d = await api(`/explore?lat=${c.lat}&lng=${c.lng}&radius=${radius}`);
    let html = "";
    const w = d.weather && d.weather.current;
    if (w) {
      const days = (d.weather.days || []).slice(0, 5).map(x =>
        `<div class="wx-day"><div class="wx-dn">${new Date(x.date + "T12:00").toLocaleDateString(undefined, { weekday: "short" })}</div><div class="wx-emoji">${x.emoji || ""}</div><div class="wx-hl">${Math.round(x.hi)}°/${Math.round(x.lo)}°</div></div>`).join("");
      html += `<div class="exp-wx"><div class="exp-wx-now">${w.emoji || ""} ${Math.round(w.temp)}° ${esc(w.label || "")}</div><div class="exp-wx-days">${days}</div></div>`;
    }
    const camps = (d.campgrounds || []).map(c2 => {
      const av = c2.available_nights > 0 ? `<span class="inv-sig" style="background:color-mix(in srgb,var(--good) 18%,transparent);color:var(--good);border-color:var(--good)">${c2.available_nights} night${c2.available_nights > 1 ? "s" : ""} available</span>` : "";
      return _expRow(c2.name || "Campground", `· ${c2.miles} mi`, av, [c2.lat, c2.lng]);
    }).join("");
    const off = (d.offroad || []).map(o =>
      _expRow(o.name, `· ${o.kind}${o.forest ? " · " + o.forest : ""}${o.miles ? " · " + o.miles + " mi" : ""}`, _expChips(o.allows))).join("");
    const places = (d.places || []).map(p => _expRow(p.name, p.kind ? `· ${p.kind}` : "", "")).join("");
    const events = (d.events || []).map(e =>
      _expRow(e.title, `· ${e.miles} mi${e.starts_at ? " · " + new Date(e.starts_at).toLocaleDateString() : ""}`, "")).join("");

    html += _expSection("Available campgrounds", icon("tent", 18), camps || empty("No campgrounds in range."));
    html += _expSection("Off-road & OHV (USFS MVUM)", icon("truck", 18), off);
    html += _expSection("Unique places", icon("pin", 18), places);
    html += _expSection("Family events", icon("ticket", 18), events);
    wrap.dataset.done = "1";
    wrap.innerHTML = html || empty("Nothing found in range yet.");
  } catch (e) { wrap.innerHTML = empty(e.message); }
}
if ($("#exp-go")) {
  $("#exp-go").onclick = () => { $("#explore-list").dataset.done = ""; _loadExplore(); };
}
// ================= AUTH / LOGIN =================
function showLogin() { const o = $("#login-overlay"); if (o) o.style.display = "flex"; }
function hideLogin() { const o = $("#login-overlay"); if (o) o.style.display = "none"; }
$("#login-card")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const email = $("#login-email").value.trim(), password = $("#login-pw").value;
  const totpEl = $("#login-totp");
  const totp = totpEl.hidden ? null : (totpEl.value.trim() || null);
  const err = $("#login-err"); err.textContent = "";
  const btn = $("#login-go"); btn.disabled = true;
  try {
    const r = await fetch("/auth/login", { method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ email, password, totp }) });
    if (r.ok) { hideLogin(); location.reload(); return; }
    const body = (await r.text()).toLowerCase();
    if (r.status === 401 && body.includes("totp")) {
      // password was accepted — reveal the 2FA step
      if (totpEl.hidden) { totpEl.hidden = false; totpEl.focus(); btn.textContent = "Verify"; }
      else { err.textContent = "Invalid 2FA code — try again."; totpEl.focus(); }
    } else {
      err.textContent = r.status === 401 ? "Invalid email or password." : ("Login failed (" + r.status + ").");
    }
    btn.disabled = false;
  } catch (e2) { err.textContent = "Network error — try again."; btn.disabled = false; }
});

async function loadAccount() {
  const box = $("#account-box"); if (!box) return;
  if (!_me || !_me.email) {
    box.innerHTML = "Auth is currently <b>open</b> (no login required). It is enforced server-side via <code>SCOUT_AUTH_REQUIRED=true</code>.";
    return;
  }
  box.innerHTML = `Signed in as <b>${esc(_me.email)}</b> <span class="role-badge">${esc(_me.role_label)}</span> — change your password, 2FA and sign out on your <a href="#" id="acct-prof">Profile</a>.`;
  $("#acct-prof").onclick = (e) => { e.preventDefault(); activateTab($('#tabs button[data-tab="profile"]')); };
}

// ================= ADMIN (user management) =================
async function loadAdmin() {
  if (can("admin:tokens")) loadTokens();
  const wrap = $("#admin-users"); if (!wrap || !can("admin:users")) return;
  let users, roles;
  try { [users, roles] = await Promise.all([api("/auth/users").then(d => d.users || []), api("/auth/roles").then(d => d.roles || [])]); }
  catch (e) { wrap.innerHTML = empty(errMsg(e)); return; }
  const opts = sel => roles.map(r => `<option value="${esc(r.name)}" ${r.name === sel ? "selected" : ""}>${esc(r.label)}</option>`).join("");
  const ar = $("#au-role"); if (ar) ar.innerHTML = opts("member");
  wrap.innerHTML = users.map(u => {
    const self = _me && u.email === _me.email;
    return `<div class="adm-row">
      <div><b>${esc(u.email)}</b>${u.totp_enabled ? " · 🔐 2FA" : ""}<br><span class="hint">since ${u.created_at ? new Date(u.created_at).toLocaleDateString() : "—"}</span></div>
      <div class="toolbar" style="margin:0">
        <select class="adm-role" data-email="${esc(u.email)}" ${self ? 'disabled title="You can’t change your own role"' : ""}>${opts(u.role)}</select>
        <button class="ghost adm-pw" data-email="${esc(u.email)}">Reset pw</button>
        ${self ? "" : `<button class="ghost link-danger adm-del" data-email="${esc(u.email)}">Remove</button>`}
      </div></div>`;
  }).join("") || empty("No users.");
}
async function loadTokens() {
  const w = $("#admin-tokens"); if (!w) return;
  let d; try { d = await api("/tokens"); } catch (e) { w.innerHTML = empty(e.message); return; }
  const ts = d.tokens || [];
  w.innerHTML = ts.length ? ts.map(t => `<div class="adm-row">
      <div><b>${esc(t.name)}</b> <span class="hint">${esc((t.scopes || []).join(", "))}</span><br>
        <span class="hint">prefix ${esc(t.prefix)} · ${t.last_used_at ? "used " + new Date(t.last_used_at).toLocaleDateString() : "never used"}</span></div>
      <div class="toolbar" style="margin:0"><button class="ghost link-danger at-del" data-id="${t.id}">Revoke</button></div>
    </div>`).join("") : empty("No API tokens yet.");
}
$("#at-add")?.addEventListener("click", async () => {
  const name = $("#at-name").value.trim(); const s = $("#at-status"); s.textContent = "";
  if (!name) { s.textContent = "Name required."; return; }
  const scopes = ["mcp", "read", "write", "admin", "n8n"].filter(x => $("#at-" + x)?.checked);
  try {
    const r = await api("/tokens", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ name, scopes }) });
    $("#at-name").value = ""; s.textContent = "Created ✓";
    window.prompt("Copy your token now — it is NOT shown again:", r.token);
    loadTokens();
  } catch (e) { s.textContent = e.message.replace(/^.*-> \d+ /, ""); }
});
$("#admin-tokens")?.addEventListener("click", async (e) => {
  const b = e.target.closest(".at-del"); if (!b) return;
  if (!confirm("Revoke this token? Apps using it will stop working.")) return;
  try { await api("/tokens/" + b.dataset.id, { method: "DELETE" }); loadTokens(); } catch (er) { alert(er.message); }
});
$("#au-add")?.addEventListener("click", async () => {
  const email = $("#au-email").value.trim(), pw = $("#au-pw").value, role = $("#au-role").value;
  const s = $("#au-status"); s.textContent = "";
  if (!email || pw.length < 8) { s.textContent = "Email + ≥8-char password required."; return; }
  try {
    await api("/auth/users", { method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ email, password: pw, role }) });
    $("#au-email").value = ""; $("#au-pw").value = "";
    s.textContent = "Added ✓"; loadAdmin();
  } catch (e) { s.textContent = e.message.replace(/^.*-> \d+ /, ""); }
});
$("#admin-users")?.addEventListener("click", async (e) => {
  const del = e.target.closest(".adm-del"), pw = e.target.closest(".adm-pw");
  if (del) {
    if (!confirm("Remove " + del.dataset.email + "?")) return;
    try { await api("/auth/users/" + encodeURIComponent(del.dataset.email), { method: "DELETE" }); loadAdmin(); }
    catch (er) { alert(er.message.replace(/^.*-> \d+ /, "")); }
  }
  if (pw) {
    const np = prompt("New password for " + pw.dataset.email + " (≥ 8 chars):");
    if (!np) return;
    try { await api("/auth/users/" + encodeURIComponent(pw.dataset.email) + "/password",
      { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ password: np }) });
      alert("Password updated."); }
    catch (er) { alert(er.message.replace(/^.*-> \d+ /, "")); }
  }
});

// ================= MAIL =================
const mailState = { folder: "inbox", id: null, timer: null, folders: null };
const FOLDER_META = { inbox: "📥 Inbox", junk: "🚫 Junk", sent: "📤 Sent", trash: "🗑 Trash" };
function fmtMailDate(ms) { try { return new Date(Number(ms)).toLocaleString(); } catch { return ""; } }
function mailHue(s) { let h = 0; for (let i = 0; i < (s || "").length; i++) h = (h * 31 + s.charCodeAt(i)) >>> 0; return h % 360; }
function avatarHtml(name, seed, big) {
  const parts = (name || "?").trim().split(/[\s@._-]+/).filter(Boolean);
  const initials = ((parts[0] || "?")[0] + (parts.length > 1 ? parts[1][0] : "")).toUpperCase();
  // harmonized palette: fixed saturation/lightness, hue-only variation (research spec)
  const hue = mailHue(seed || name || "");
  return `<div class="mail-av${big ? " big" : ""}" style="background:hsl(${hue} 48% 46%)">${esc(initials)}</div>`;
}
function relTime(ms) {
  const d = new Date(Number(ms)), now = new Date();
  if (d.toDateString() === now.toDateString()) return d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  const y = new Date(now); y.setDate(now.getDate() - 1);
  if (d.toDateString() === y.toDateString()) return "Yesterday";
  if (now - d < 6 * 864e5) return d.toLocaleDateString([], { weekday: "short" });
  if (d.getFullYear() === now.getFullYear()) return d.toLocaleDateString([], { month: "short", day: "numeric" });
  return d.toLocaleDateString([], { month: "short", day: "numeric", year: "2-digit" });
}

async function loadMail() {
  let st = {};
  try { st = await api("/mail/status"); } catch { return; }   // 401 → login overlay
  $("#mail-addr").textContent = st.address ? ("📬 " + st.address) : "";
  const s = $("#mail-status");
  s.innerHTML = st.via && st.via !== "none" ? `sending via <b>${esc(st.via)}</b>`
    : "Receiving is live. Add a sender (Resend key or DKIM) to send.";
  await Promise.all([renderFolders(), loadMailList(), loadMailBadge()]);   // parallel, not sequential
  if (mailState.timer) clearInterval(mailState.timer);
  mailState.timer = setInterval(mailRefresh, 7000);   // auto-refresh every few seconds
}
async function mailRefresh() {
  if (!$("#mail").classList.contains("active")) { clearInterval(mailState.timer); mailState.timer = null; return; }
  await renderFolders(); await loadMailList(true); loadMailBadge();
}

async function renderFolders() {
  let f; try { f = await api("/mail/folders"); } catch { return; }
  mailState.folders = f;
  const counts = f.counts || {};
  const item = (name, label) => {
    const c = counts[name] || { total: 0, unread: 0 };
    const badge = c.unread ? ` <span class="fld-unread">${c.unread}</span>` : "";
    const tot = c.total ? `<span class="fld-total">${c.total}</span>` : "";
    return `<button class="fld${name === mailState.folder ? " sel" : ""}" data-folder="${esc(name)}">
      <span>${label}${badge}</span>${tot}</button>`;
  };
  let html = item("inbox", FOLDER_META.inbox);
  (f.custom || []).forEach(n => {
    html += `<div class="fld-row">${item(n, "📁 " + esc(n))}<button class="fld-del" data-delfolder="${esc(n)}" title="Delete folder">✕</button></div>`;
  });
  html += `<button class="fld-add" id="fld-add">+ New folder</button>`;
  html += item("junk", FOLDER_META.junk) + item("sent", FOLDER_META.sent) + item("trash", FOLDER_META.trash);
  if (mailState.folder === "trash" && (counts.trash || {}).total) html += `<button class="fld-empty" id="fld-empty">Empty Trash</button>`;
  $("#mail-folders").innerHTML = html;
}

async function loadMailList(preserve) {
  const wrap = $("#mail-list");
  const scroll = preserve ? wrap.scrollTop : 0;
  if (!preserve) wrap.innerHTML = `<div class="hint">Loading…</div>`;
  let d; try { d = await api("/mail/messages?folder=" + encodeURIComponent(mailState.folder)); }
  catch (e) { if (!preserve) wrap.innerHTML = empty(e.message); return; }
  const msgs = d.messages || [];
  if (!msgs.length) { wrap.innerHTML = empty("Nothing in " + (FOLDER_META[mailState.folder] || mailState.folder) + "."); return; }
  const sent = mailState.folder === "sent";
  wrap.innerHTML = msgs.map(m => {
    const seed = sent ? (m.recipient || "") : (m.sender || "");
    const who = (sent ? (m.from_name || m.recipient) : (m.from_name || m.sender)) || "(unknown)";
    const unseen = !m.seen && !sent;
    return `<div class="mail-row${unseen ? " unseen" : ""}${Number(m.id) === Number(mailState.id) ? " sel" : ""}" data-mid="${m.id}">
      ${avatarHtml(who, seed)}
      <div class="mail-rmain">
        <div class="mail-rtop"><span class="mail-from">${sent ? "To " : ""}${esc(who)}</span><span class="mail-time">${relTime(m.received_at)}</span></div>
        <div class="mail-subj">${esc(m.subject || "(no subject)")}</div>
        <div class="mail-snip">${esc(m.snippet || "")}</div>
      </div></div>`;
  }).join("");
  if (preserve) wrap.scrollTop = scroll;
}

async function listingTake(id) {
  const box = $("#ai-take-box"); if (!box) return;
  box.innerHTML = `<div class="ai-take"><div class="ai-take-h">✨ Scout AI</div><div class="ai-take-body hint">Analyzing this listing…</div></div>`;
  let r; try { r = await api("/ai/listing/take", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ id: String(id) }) }); }
  catch (e) { box.innerHTML = `<div class="ai-take"><div class="ai-take-body hint">${esc(e.message.replace(/^.*-> \d+ /, ""))}</div></div>`; return; }
  const t = r.error === "no_key" ? "Add an Anthropic key in Settings → Integrations to enable AI."
    : r.error ? "Couldn’t analyze this listing." : (r.text || "");
  box.innerHTML = `<div class="ai-take"><div class="ai-take-h">✨ Investor take</div>
    <div class="ai-take-body">${r.error ? esc(t) : esc(t).replace(/\n/g, "<br>")}</div></div>`;
}
async function mailAISummary(id) {
  let box = $("#mail-ai");
  if (!box) { box = document.createElement("div"); box.id = "mail-ai"; box.className = "mail-ai";
    $(".mail-vhead").insertAdjacentElement("afterend", box); }
  box.innerHTML = `<div class="mail-ai-h">✨ Scout AI</div><div class="mail-ai-body hint">Reading the message…</div>`;
  let r; try { r = await api("/ai/mail/summarize", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ id: Number(id) }) }); }
  catch (e) { box.innerHTML = `<div class="mail-ai-h">✨ Scout AI</div><div class="mail-ai-body hint">${esc(e.message.replace(/^.*-> \d+ /, ""))}</div>`; return; }
  const msg = r.error === "no_key" ? "Add an Anthropic key in Settings → Integrations to enable AI."
    : r.error ? "Couldn’t summarize this message." : (r.text || "");
  box.innerHTML = `<div class="mail-ai-h">✨ Summary <button class="mail-ai-x" onclick="this.closest('#mail-ai').remove()">✕</button></div>
    <div class="mail-ai-body">${r.error ? esc(msg) : esc(msg).replace(/\n/g, "<br>")}</div>`;
}
function renderHtmlFrame(html, loadRemote) {
  const csp = loadRemote
    ? "default-src 'none'; img-src * data: https: http:; style-src 'unsafe-inline'; font-src data: https:; media-src *"
    : "default-src 'none'; img-src data:; style-src 'unsafe-inline'; font-src data:";
  const doc = `<!doctype html><html><head><meta charset="utf-8"><base target="_blank">
    <meta http-equiv="Content-Security-Policy" content="${csp}">
    <style>body{font:14px/1.55 -apple-system,Segoe UI,Roboto,sans-serif;color:#111;background:#fff;margin:12px}
    img{max-width:100%;height:auto}a{color:#1a56db}</style></head><body>${html}</body></html>`;
  const ifr = $("#mail-view .mail-iframe"); if (ifr) ifr.srcdoc = doc;
}

async function openMail(id) {
  mailState.id = id;
  $$("#mail-list .mail-row").forEach(r => r.classList.toggle("sel", Number(r.dataset.mid) === Number(id)));
  const v = $("#mail-view"); v.innerHTML = `<div class="hint">Loading…</div>`;
  let m; try { m = await api("/mail/messages/" + id); } catch (e) { v.innerHTML = empty(e.message); return; }
  const hasHtml = !!(m.html && m.html.trim());
  const remoteRefs = hasHtml && /<img|background(-image)?\s*[:=]|url\(/i.test(m.html);
  v.dataset.mid = id; v.dataset.folder = m.folder || "inbox"; v._html = m.html || "";
  v.dataset.sender = m.sender || ""; v.dataset.subject = m.subject || "";
  v.innerHTML = `
    <div class="mail-vhead">
      <div class="mail-vtop">
        <div class="mail-vsubj">${esc(m.subject || "(no subject)")}</div>
        <div class="mail-vactions">
          ${aiOn() && can("ai:use") ? `<button class="ghost" data-act="summarize" title="Summarize with AI">✨ Summarize</button>` : ""}
          ${can("mail:send") ? `<button class="ghost" data-act="reply">Reply</button>` : ""}
          <button class="ghost mail-kebab" data-act="menu" title="More">⋯</button>
          <div class="mail-menu" hidden>
            ${aiOn() && can("ai:use") ? `<button data-act="aireply">✨ Draft AI reply</button>` : ""}
            <button data-act="headers">View headers</button>
            <button data-act="move">Move to…</button>
            ${m.folder === "junk" ? '<button data-act="notjunk">Not junk</button>' : '<button data-act="junk">Mark as junk</button>'}
            <button data-act="delete" class="link-danger">${m.folder === "trash" ? "Delete forever" : "Delete"}</button>
          </div>
        </div>
      </div>
      <div class="mail-vfrom">
        ${avatarHtml(m.from_name || m.sender, m.sender, true)}
        <div class="mail-vfrom-t">
          <div class="mail-vname">${esc(m.from_name || m.sender || "")}</div>
          <div class="mail-vmeta">${esc(m.sender || "")} → ${esc(m.recipient || "")} · ${fmtMailDate(m.received_at)}</div>
        </div>
      </div>
    </div>
    ${hasHtml
      ? `${remoteRefs ? '<div class="mail-imgbar">🛡 Remote images blocked for privacy. <a href="#" data-act="loadimg">Load images</a></div>' : ""}
         <iframe class="mail-iframe" sandbox="allow-popups allow-popups-to-escape-sandbox"></iframe>`
      : `<pre class="mail-body">${esc(m.body || "(no readable text body)")}</pre>`}`;
  if (hasHtml) renderHtmlFrame(m.html, false);
}

// reading-pane actions (delegated)
$("#mail-view")?.addEventListener("click", async (e) => {
  const a = e.target.closest("[data-act]"); if (!a) return;
  const act = a.dataset.act, v = $("#mail-view"), id = v.dataset.mid;
  if (act === "loadimg") { e.preventDefault(); renderHtmlFrame(v._html, true); const bar = $(".mail-imgbar"); if (bar) bar.remove(); return; }
  if (act === "menu") { const mn = $(".mail-menu"); if (mn) mn.hidden = !mn.hidden; return; }
  const reSubj = () => { const s = v.dataset.subject || ""; return s.startsWith("Re:") ? s : "Re: " + s; };
  if (act === "reply") { composeMail({ to: v.dataset.sender || "", subject: reSubj() }); return; }
  if (act === "summarize") { mailAISummary(id); return; }
  if (act === "aireply") {
    const mn = $(".mail-menu"); if (mn) mn.hidden = true;
    a.textContent = "Drafting…";
    let r; try { r = await api("/ai/mail/reply", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ id: Number(id) }) }); }
    catch (e) { alert(e.message.replace(/^.*-> \d+ /, "")); return; }
    if (r.error === "no_key") { alert("Add an Anthropic key in Settings → Integrations to use AI."); return; }
    composeMail({ to: v.dataset.sender || "", subject: reSubj(), body: (r.text || "") });
    return;
  }
  if (act === "headers") {
    let h = ""; try { h = (await api("/mail/messages/" + id + "/headers")).headers; } catch {}
    $("#modal-body").innerHTML = `<h3 style="margin-top:0">Headers</h3><pre class="mail-headers">${esc(h || "(none)")}</pre>`;
    $("#modal").style.display = "flex"; return;
  }
  if (act === "move") {
    const f = mailState.folders || { custom: [] };
    const opts = ["inbox", ...(f.custom || []), "junk", "sent", "trash"].filter(x => x !== v.dataset.folder);
    const mn = $(".mail-menu");
    mn.innerHTML = opts.map(o => `<button data-act="moveto" data-folder="${esc(o)}">→ ${esc(FOLDER_META[o] || o)}</button>`).join("");
    return;
  }
  if (act === "moveto") { await api("/mail/messages/" + id + "/move", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ folder: a.dataset.folder }) }); afterMailChange(); return; }
  if (act === "junk") { await api("/mail/messages/" + id + "/move", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ folder: "junk" }) }); afterMailChange(); return; }
  if (act === "notjunk") { await api("/mail/messages/" + id + "/move", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ folder: "inbox" }) }); afterMailChange(); return; }
  if (act === "delete") {
    const hard = v.dataset.folder === "trash";
    if (hard && !confirm("Permanently delete this message?")) return;
    await api("/mail/messages/" + id + (hard ? "?hard=true" : ""), { method: "DELETE" }); afterMailChange(); return;
  }
});
function afterMailChange() {
  mailState.id = null;
  $("#mail-view").innerHTML = `<div class="mail-empty"><div class="mail-empty-ic">✉️</div><div>Select a message to read</div></div>`;
  renderFolders(); loadMailList(); loadMailBadge();
}

function composeMail(pre = {}) {
  $("#modal-body").innerHTML = `<h3 style="margin-top:0">New message</h3>
    <div class="mail-form">
      <input id="cm-to" placeholder="to@example.com" value="${esc(pre.to || "")}">
      <input id="cm-subj" placeholder="Subject" value="${esc(pre.subject || "")}">
      <textarea id="cm-body" rows="10" placeholder="Write your message…">${esc(pre.body || "")}</textarea>
      <div class="toolbar"><button id="cm-send">Send</button><span id="cm-status" class="hint"></span></div>
    </div>`;
  $("#modal").style.display = "flex";
  $("#cm-send").onclick = async () => {
    const to = $("#cm-to").value.trim(); const status = $("#cm-status");
    if (!to) { status.textContent = "Recipient required."; return; }
    $("#cm-send").disabled = true; status.textContent = "Sending…";
    try {
      await api("/mail/send", { method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({ to, subject: $("#cm-subj").value, body: $("#cm-body").value }) });
      status.textContent = "Sent ✓";
      setTimeout(() => { $("#modal").style.display = "none"; renderFolders(); loadMailList(); }, 700);
    } catch (e) { status.textContent = e.message.replace(/^.*-> \d+ /, ""); $("#cm-send").disabled = false; }
  };
}
async function loadMailBadge() {
  if (!can("mail:view")) return;
  try { const d = await api("/mail/unread"); const b = $("#mail-badge");
    if (d.count > 0) { b.textContent = d.count; b.hidden = false; } else { b.hidden = true; } } catch {}
}
$("#mail-list")?.addEventListener("click", (e) => { const r = e.target.closest(".mail-row"); if (r) openMail(Number(r.dataset.mid)); });
$("#mail-folders")?.addEventListener("click", async (e) => {
  const f = e.target.closest(".fld"), del = e.target.closest(".fld-del");
  if (e.target.id === "fld-add") {
    const name = prompt("New folder name:"); if (!name) return;
    try { await api("/mail/folders", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ name }) }); renderFolders(); }
    catch (er) { alert(er.message.replace(/^.*-> \d+ /, "")); }
    return;
  }
  if (e.target.id === "fld-empty") { if (!confirm("Permanently delete everything in Trash?")) return;
    await api("/mail/trash/empty", { method: "POST" }); afterMailChange(); return; }
  if (del) { if (!confirm("Delete folder “" + del.dataset.delfolder + "”? Its mail moves to Inbox.")) return;
    await api("/mail/folders/" + encodeURIComponent(del.dataset.delfolder), { method: "DELETE" }); renderFolders(); return; }
  if (f) { mailState.folder = f.dataset.folder; mailState.id = null;
    $("#mail-view").innerHTML = `<div class="mail-empty"><div class="mail-empty-ic">✉️</div><div>Select a message to read</div></div>`;
    renderFolders(); loadMailList(); }
});
$("#mail-compose")?.addEventListener("click", () => composeMail());

// ================= DYNAMIC PAGES (registry) =================
let _pagesCache = {};
async function loadPages() {
  if (!can("data:view")) return;
  let pages = [];
  try { pages = (await api("/pages")).pages || []; } catch { return; }
  _pagesCache = {};
  $$('#tabs button[data-dynamic]').forEach(e => e.remove());
  $$('section[data-dynamic]').forEach(e => e.remove());
  const nav = $("#tabs");
  let host = $("#dynamic-pages-host");
  if (!host) { host = document.createElement("div"); host.id = "dynamic-pages-host"; document.querySelector("main").appendChild(host); }
  pages.forEach(p => {
    _pagesCache[p.slug] = p;
    const btn = document.createElement("button");
    btn.dataset.tab = "page-" + p.slug; btn.dataset.dynamic = "1";
    btn.innerHTML = (p.icon ? esc(p.icon) + " " : "") + esc(p.title);
    btn.onclick = () => activateTab(btn);
    nav.appendChild(btn);
    const sec = document.createElement("section");
    sec.id = "page-" + p.slug; sec.className = "tab"; sec.dataset.dynamic = "1";
    host.appendChild(sec);
  });
}
async function renderPage(slug) {
  const p = _pagesCache[slug], sec = $("#page-" + slug); if (!p || !sec) return;
  sec.innerHTML = `<div class="hint">Loading…</div>`;
  if (p.type === "collection") return renderCollectionPage(p, sec);
  if (p.type === "webhook") return renderWebhookPage(p, sec);
  sec.innerHTML = empty("Unknown page type.");
}
function fmtCell(v) { return v == null ? "" : (typeof v === "object" ? JSON.stringify(v) : String(v)); }
async function renderCollectionPage(p, sec) {
  const coll = (p.spec || {}).collection;
  if (!coll) { sec.innerHTML = empty("Page has no collection configured."); return; }
  let cdef = {}; try { cdef = await api("/collections/" + encodeURIComponent(coll)); } catch {}
  const fields = cdef.fields || [];
  const cols = (p.spec.columns && p.spec.columns.length) ? p.spec.columns : fields.map(f => f.key);
  let recs = [];
  try { recs = (await api("/collections/" + encodeURIComponent(coll) + "/records?limit=500")).records || []; }
  catch (e) { sec.innerHTML = empty(e.message); return; }
  sec.innerHTML = `<div class="toolbar"><h3 style="margin:0">${esc(p.title)}</h3>
      <span class="hint">${recs.length} record(s)</span>
      <button id="pg-add-${esc(p.slug)}" style="margin-left:auto">＋ Add</button></div>` +
    (recs.length ? `<div style="overflow:auto"><table class="pg-table"><thead><tr>${
        cols.map(c => `<th>${esc(c)}</th>`).join("")}<th></th></tr></thead><tbody>${
        recs.map(r => `<tr>${cols.map(c => `<td>${esc(fmtCell(r.data[c]))}</td>`).join("")}<td><button class="ghost link-danger pg-del" data-id="${r.id}">✕</button></td></tr>`).join("")
      }</tbody></table></div>` : empty("No records yet — click ＋ Add."));
  $("#pg-add-" + p.slug).onclick = () => pageAddRecord(p, fields);
  sec.querySelectorAll(".pg-del").forEach(b => b.onclick = async () => {
    if (!confirm("Delete this record?")) return;
    try { await api("/collections/" + encodeURIComponent(coll) + "/records/" + b.dataset.id, { method: "DELETE" }); renderPage(p.slug); } catch (e) { alert(e.message); }
  });
}
function pageAddRecord(p, fields) {
  const f = fields.length ? fields : [{ key: "value", type: "string" }];
  $("#modal-body").innerHTML = `<h3 style="margin-top:0">Add to ${esc(p.title)}</h3><div class="mail-form">${
    f.map(fl => fl.type === "geo"
      ? `<label class="hint">${esc(fl.label || fl.key)} (lat,lng)<input data-k="${esc(fl.key)}" data-geo="1" placeholder="43.61,-116.20"></label>`
      : fl.type === "bool"
      ? `<label class="hint"><input type="checkbox" data-k="${esc(fl.key)}"> ${esc(fl.label || fl.key)}</label>`
      : fl.type === "select"
      ? `<label class="hint">${esc(fl.label || fl.key)}<select data-k="${esc(fl.key)}">${(fl.options || []).map(o => `<option>${esc(o)}</option>`).join("")}</select></label>`
      : `<label class="hint">${esc(fl.label || fl.key)}<input data-k="${esc(fl.key)}" type="${fl.type === "number" ? "number" : "text"}"></label>`
    ).join("")}<div class="toolbar"><button id="pg-save">Save</button><span id="pg-status" class="hint"></span></div></div>`;
  $("#modal").style.display = "flex";
  $("#pg-save").onclick = async () => {
    const data = {};
    $$("#modal-body [data-k]").forEach(el => {
      const k = el.dataset.k;
      if (el.type === "checkbox") data[k] = el.checked;
      else if (el.dataset.geo) { const [la, ln] = el.value.split(",").map(Number); if (!isNaN(la) && !isNaN(ln)) data[k] = { lat: la, lng: ln }; }
      else if (el.value !== "") data[k] = el.type === "number" ? Number(el.value) : el.value;
    });
    try { await api("/collections/" + encodeURIComponent(p.spec.collection) + "/records", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ data }) });
      $("#modal").style.display = "none"; renderPage(p.slug);
    } catch (e) { $("#pg-status").textContent = e.message.replace(/^.*-> \d+ /, ""); }
  };
}
async function renderWebhookPage(p, sec) {
  let d; try { d = await api("/pages/" + encodeURIComponent(p.slug) + "/data"); } catch (e) { sec.innerHTML = empty(e.message); return; }
  const head = `<div class="toolbar"><h3 style="margin:0">${esc(p.title)}</h3></div>`;
  if (d.mode === "embed_html") {
    sec.innerHTML = head + `<iframe class="pg-frame" sandbox="allow-popups allow-popups-to-escape-sandbox"></iframe>`;
    sec.querySelector(".pg-frame").srcdoc = `<!doctype html><meta charset="utf-8"><base target="_blank"><style>body{font:14px/1.5 -apple-system,Segoe UI,Roboto,sans-serif;color:#111;background:#fff;margin:12px}</style>${d.content || ""}`;
  } else {
    const rows = Array.isArray(d.json) ? d.json : (d.json && d.json.data) || [];
    const cols = rows.length ? Object.keys(rows[0]) : [];
    sec.innerHTML = head + (rows.length ? `<div style="overflow:auto"><table class="pg-table"><thead><tr>${
        cols.map(c => `<th>${esc(c)}</th>`).join("")}</tr></thead><tbody>${
        rows.map(r => `<tr>${cols.map(c => `<td>${esc(fmtCell(r[c]))}</td>`).join("")}</tr>`).join("")
      }</tbody></table></div>` : empty("No data returned by the webhook."));
  }
}

// ================= AUTOMATIONS (n8n) =================
async function initAutoTab() {
  const t = $("#auto-tab"); if (t) t.hidden = !(_me && can("automations:view"));
}
async function loadAutomations() {
  let st = {}; try { st = await api("/n8n/status"); } catch (e) { $("#n8n-status").textContent = e.message; return; }
  const open = $("#n8n-open"), wrap = $("#n8n-frame-wrap"), status = $("#n8n-status");
  const openUrl = st.sso_url || st.url;   // SSO link logs you straight in when configured
  open.hidden = !openUrl;
  if (openUrl) open.href = openUrl;
  // Embed the editor inline only when enabled (n8n must allow framing — prod via Caddy).
  wrap.innerHTML = (st.url && st.embed) ? `<iframe class="n8n-frame" src="${esc(st.url)}"></iframe>` : "";
  status.innerHTML = !st.configured
    ? "n8n API key not set — add it in <b>Settings → Integrations → n8n</b>."
    : (!st.url ? "Set the n8n URL (app setting <code>n8n_url</code>) to enable the editor link."
      : (st.embed ? "" : "Use <b>Open n8n editor ↗</b> to build flows (inline embed is enabled in production)."));
  const w = $("#n8n-workflows");
  let d; try { d = await api("/n8n/workflows"); } catch (e) { w.innerHTML = empty(e.message); return; }
  const wf = d.workflows || [];
  w.innerHTML = wf.length ? wf.map(x => `<div class="row"><div><b>${esc(x.name)}</b> <span class="hint">${x.active ? "🟢 active" : "⚪ inactive"}</span></div>
      <button class="ghost n8n-tog" data-id="${esc(x.id)}" data-active="${x.active ? 1 : 0}">${x.active ? "Deactivate" : "Activate"}</button></div>`).join("")
    : empty("No workflows yet — build them in the n8n editor or via Claude (MCP).");
  w.querySelectorAll(".n8n-tog").forEach(b => b.onclick = async () => {
    try { await api("/n8n/workflows/" + encodeURIComponent(b.dataset.id) + "/activate?active=" + (b.dataset.active === "1" ? "false" : "true"), { method: "POST" }); loadAutomations(); }
    catch (e) { alert(e.message.replace(/^.*-> \d+ /, "")); }
  });
}

// ================= PROFILE (every signed-in user; the avatar in the header) =================
async function loadProfile() {
  const me = await loadMe();
  const head = $("#prof-head"); if (!head) return;
  if (!me || !me.email) { head.innerHTML = empty("Sign-in is turned off, so there's no account to manage."); return; }
  head.innerHTML = `<div class="prof-id"><div class="prof-av">${esc(me.email[0].toUpperCase())}</div>
    <div><div class="prof-email">${esc(me.email)}</div>
      <div class="hint"><span class="role-badge">${esc(me.role_label)}</span> · member since ${me.created_at ? new Date(me.created_at).toLocaleDateString() : "—"}</div></div></div>`;
  render2fa(me);
  const pages = Object.entries(TAB_PERM).filter(([t, p]) => can(p) && $(`#tabs button[data-tab="${t}"]`))
    .map(([t]) => $(`#tabs button[data-tab="${t}"]`).childNodes[0].textContent.trim());
  $("#prof-access").innerHTML = me.permissions.includes("*") ? "Full access — you're an admin."
    : `Your <b>${esc(me.role_label)}</b> role can open: ${pages.map(esc).join(", ") || "no pages yet"}. Ask an admin if you need more.`;
  const ts = $("#prof-theme"); if (ts) ts.value = document.body.classList.contains("light") ? "light" : "dark";
}
function render2fa(me) {
  const box = $("#prof-2fa");
  const post = (url, body) => api(url, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
  if (me.totp_enabled) {
    box.innerHTML = `<div class="hint">🔐 Two-factor is <b>on</b> — sign-in asks for a code from your authenticator app.</div>
      <div class="toolbar" style="margin-top:8px"><button id="prof-2fa-off" class="ghost link-danger">Turn off 2FA</button></div><div id="prof-2fa-box"></div>`;
    $("#prof-2fa-off").onclick = () => {
      $("#prof-2fa-box").innerHTML = `<div class="form-grid" style="margin-top:8px">
          <label>Password<input id="p2-pw" type="password" autocomplete="current-password"></label>
          <label>Current 2FA code<input id="p2-code" inputmode="numeric" autocomplete="one-time-code"></label></div>
        <div class="toolbar"><button id="p2-go" class="ghost link-danger">Confirm — turn off 2FA</button><span id="p2-st" class="hint"></span></div>`;
      $("#p2-go").onclick = async () => {
        try { await post("/auth/totp/disable", { password: $("#p2-pw").value, code: $("#p2-code").value.trim() });
          toast("2FA turned off"); loadProfile(); } catch (e) { $("#p2-st").textContent = errMsg(e); }
      };
    };
  } else {
    box.innerHTML = `<div class="hint">Add a second step at sign-in with an authenticator app (Google Authenticator, Authy, 1Password…).</div>
      <div class="toolbar" style="margin-top:8px"><button id="prof-2fa-on">Set up 2FA</button></div><div id="prof-2fa-box"></div>`;
    $("#prof-2fa-on").onclick = async () => {
      let en; try { en = await api("/auth/totp/enroll", { method: "POST" }); } catch (e) { return alert(errMsg(e)); }
      $("#prof-2fa-box").innerHTML = `<div class="hint" style="margin-top:8px">Scan this with your authenticator app, then enter the 6-digit code it shows:</div>
        <div class="totp-qr">${en.qr_svg || ""}</div>
        <div class="hint">Can't scan? Enter this key: <code style="word-break:break-all">${esc(en.secret || "")}</code></div>
        <div class="toolbar"><input id="p2-vcode" placeholder="6-digit code" inputmode="numeric" autocomplete="one-time-code"><button id="p2-verify">Turn on 2FA</button><span id="p2-st" class="hint"></span></div>`;
      $("#p2-verify").onclick = async () => {
        try { await post("/auth/totp/verify", { code: $("#p2-vcode").value.trim() }); toast("2FA is on"); loadProfile(); }
        catch (e) { $("#p2-st").textContent = errMsg(e); }
      };
    };
  }
}
$("#prof-pw-save")?.addEventListener("click", async () => {
  const cur = $("#prof-pw-cur").value, nw = $("#prof-pw-new").value, cf = $("#prof-pw-conf").value, st = $("#prof-pw-status");
  st.textContent = "";
  if (nw.length < 8) { st.textContent = "New password must be at least 8 characters."; return; }
  if (nw !== cf) { st.textContent = "The new passwords don't match."; return; }
  try {
    await api("/auth/me/password", { method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ current_password: cur, new_password: nw }) });
    ["#prof-pw-cur", "#prof-pw-new", "#prof-pw-conf"].forEach(s => $(s).value = "");
    st.textContent = "Password updated ✓";
  } catch (e) { st.textContent = errMsg(e); }
});
$("#prof-theme")?.addEventListener("change", e => applyTheme(e.target.value));
$("#prof-logout")?.addEventListener("click", async () => { try { await fetch("/auth/logout", { method: "POST" }); } catch {} location.reload(); });
$("#admin-users")?.addEventListener("change", async (e) => {
  const s = e.target.closest(".adm-role"); if (!s) return;
  try {
    await api("/auth/users/" + encodeURIComponent(s.dataset.email) + "/role",
      { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ role: s.value }) });
    toast(`${s.dataset.email} is now ${s.options[s.selectedIndex].text}`);
  } catch (er) { alert(errMsg(er)); loadAdmin(); }
});

// ================= ROLES (admin) =================
const rolesState = { catalog: [], roles: [], sel: null };
async function loadRoles() {
  let d; try { d = await api("/auth/roles"); } catch (e) { $("#roles-list").innerHTML = empty(errMsg(e)); return; }
  rolesState.catalog = d.catalog; rolesState.roles = d.roles;
  if (rolesState.sel !== "__new" && !d.roles.some(r => r.name === rolesState.sel)) rolesState.sel = d.roles[0]?.name || null;
  renderRoleList(); renderRoleEditor();
}
function renderRoleList() {
  $("#roles-list").innerHTML = rolesState.roles.map(r => `<button class="role-item ${r.name === rolesState.sel ? "active" : ""}" data-role="${esc(r.name)}">
      <b>${esc(r.label)}</b><span class="hint">${r.builtin ? "built-in · " : ""}${r.users} user${r.users === 1 ? "" : "s"} · ${r.permissions.includes("*") ? "full access" : r.permissions.length + " permissions"}</span></button>`).join("")
    + `<button class="role-item role-new ${rolesState.sel === "__new" ? "active" : ""}" data-role="__new">＋ New role</button>`;
}
$("#roles-list")?.addEventListener("click", (e) => {
  const b = e.target.closest("[data-role]"); if (!b) return;
  rolesState.sel = b.dataset.role; renderRoleList(); renderRoleEditor();
});
function renderRoleEditor() {
  const ed = $("#roles-editor"), isNew = rolesState.sel === "__new";
  const r = isNew ? { name: "", label: "", description: "", permissions: ["dashboard:view"], builtin: false, users: 0 }
                  : rolesState.roles.find(x => x.name === rolesState.sel);
  if (!r) { ed.innerHTML = empty("Pick a role."); return; }
  const locked = r.permissions.includes("*"), have = new Set(r.permissions);
  const rows = rolesState.catalog.map(pg => `<div class="perm-row"><div class="perm-page">${esc(pg.label)}</div><div class="perm-acts">${
      pg.actions.map(a => { const p = `${pg.page}:${a.key}`;
        return `<label class="perm-cell"><input type="checkbox" data-perm-key="${esc(p)}" data-page="${esc(pg.page)}" data-action="${esc(a.key)}" ${locked || have.has(p) ? "checked" : ""} ${locked ? "disabled" : ""}> ${esc(a.label)}</label>`; }).join("")
    }</div></div>`).join("");
  ed.innerHTML = `
    <div class="form-grid">
      ${isNew ? `<label>Role id<input id="re-name" placeholder="e.g. family" maxlength="31"></label>` : ""}
      <label>Name<input id="re-label" value="${esc(r.label)}" ${locked ? "disabled" : ""} placeholder="e.g. Family"></label>
      <label style="grid-column:1/-1">Description<input id="re-desc" value="${esc(r.description || "")}" ${locked ? "disabled" : ""} placeholder="Who is this role for?"></label>
    </div>
    ${locked ? `<div class="hint" style="margin-bottom:10px">🔒 The admin role always has full access to everything and can't be edited.</div>`
      : `<div class="toolbar" style="margin:2px 0 8px"><span class="hint">Pages this role can open, and what it can do on each. Ticking any action also grants view.</span>
         <button class="ghost" id="re-allview">All pages: view</button><button class="ghost" id="re-clear">Clear</button></div>`}
    <div class="perm-rows">${rows}</div>
    ${locked ? "" : `<div class="toolbar" style="margin-top:12px">
      <button id="re-save">${isNew ? "Create role" : "Save changes"}</button>
      ${!isNew && !r.builtin ? `<button id="re-del" class="ghost link-danger">Delete role</button>` : ""}
      <span id="re-status" class="hint"></span></div>`}`;
  if (locked) return;
  const boxes = () => $$("#roles-editor input[data-perm-key]");
  ed.onchange = (e) => {           // an action implies view; unticking view clears that page's actions
    const c = e.target; if (!c.dataset || !c.dataset.permKey) return;
    const page = boxes().filter(x => x.dataset.page === c.dataset.page);
    const view = page.find(x => x.dataset.action === "view");
    if (c.checked && c.dataset.action !== "view" && view) view.checked = true;
    if (!c.checked && c.dataset.action === "view") page.forEach(x => x.checked = false);
  };
  $("#re-allview").onclick = () => boxes().forEach(x => { if (x.dataset.action === "view") x.checked = true; });
  $("#re-clear").onclick = () => boxes().forEach(x => x.checked = false);
  $("#re-save").onclick = async () => {
    const st = $("#re-status"); st.textContent = "";
    const body = { label: $("#re-label").value.trim(), description: $("#re-desc").value.trim(),
                   permissions: boxes().filter(x => x.checked).map(x => x.dataset.permKey) };
    if (isNew) body.name = $("#re-name").value.trim().toLowerCase();
    if (!body.label) { st.textContent = "Give the role a name."; return; }
    const hdr = { "content-type": "application/json" };
    try {
      if (isNew) rolesState.sel = (await api("/auth/roles", { method: "POST", headers: hdr, body: JSON.stringify(body) })).name;
      else await api("/auth/roles/" + encodeURIComponent(r.name), { method: "PUT", headers: hdr, body: JSON.stringify(body) });
      toast(isNew ? "Role created" : "Role saved"); loadRoles();
    } catch (e) { st.textContent = errMsg(e); }
  };
  const del = $("#re-del");
  if (del) del.onclick = async () => {
    let target = "";
    if (r.users) {
      const others = rolesState.roles.filter(x => x.name !== r.name).map(x => x.name).join(", ");
      target = prompt(`${r.users} user(s) have “${r.label}”. Move them to which role?\n(${others})`, "member");
      if (!target) return;
    } else if (!confirm(`Delete the “${r.label}” role?`)) return;
    try {
      await api("/auth/roles/" + encodeURIComponent(r.name) + (target ? "?reassign=" + encodeURIComponent(target.trim()) : ""), { method: "DELETE" });
      rolesState.sel = null; toast("Role deleted"); loadRoles();
    } catch (e) { $("#re-status").textContent = errMsg(e); }
  };
}

hydrateIcons();
applyFeatures();
loadHealth(); loadVersion();
attachAutocomplete($("#home-loc"), x => state._homePick = x);
setInterval(loadHealth, 20000);
$("#cm-later").onclick = () => closeCaptchaModal();          // stays dismissed; banner remains
$("#captcha-solve").onclick = () => {                        // re-open from the banner
  const u = $("#captcha-open").getAttribute("href");
  if (u && u !== "#") openCaptchaModal(u, $("#captcha-msg").textContent);
};
$("#profile-btn")?.addEventListener("click", () => activateTab($('#tabs button[data-tab="profile"]')));
// Role-gated startup waits for /auth/me so we never fire requests the role can't make.
loadMe().then(() => {
  loadPages();
  initAutoTab();
  loadHome().then(() => { if (can("dashboard:view")) loadDashboard(); });
  loadMailBadge(); setInterval(loadMailBadge, 60000);
  pollCaptcha();          // app-wide CAPTCHA watch — only for roles that can solve them
});
