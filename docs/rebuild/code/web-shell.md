# Code analysis: web app shell and style

Date: 2026-11-14.
Part: web app shell and style.
Size: 3 files, 1,128 lines, 71 KB.

## 1. Summary

- The shell is one static HTML page. It has 17 tab buttons and 17 sections. One stylesheet holds all styles. No build step exists.
- The information architecture is flat. The Dashboard is the default view. The Map is the second tab.
- Listings, campgrounds and events each have a tab and a map layer. The same data has two user interfaces and two filter sets.
- The design tokens are the best code in this part. 18 CSS variables give a dark theme and a light theme. Keep them.
- Outside the tokens, the stylesheet has no scale. It has 25 font sizes, 16 z-index values and 8 breakpoint widths.
- The Window Shop mode is the "drive with me" view that the owner wants to keep. Its layout fits a phone in a car. Keep it.
- The mobile layout is a desktop layout that shrinks. The tab bar is a scroll strip with a hidden scrollbar. The page has no safe-area rules for an iPhone.
- Accessibility is weak. The page has 3 ARIA attributes. 24 of 71 form controls have no label. The dialogs have no dialog semantics.
- The page loads Leaflet from unpkg.com and the Inter font from Google Fonts. Neither load has an integrity hash. The server sends no Content-Security-Policy header.
- This part makes no server-side outbound request. Each third-party request leaves from the user's device.
- A map-first layout can replace the 17 tabs with 5 destinations: Map, Feed, Compare, Data and Settings.
- Recommendation: rewrite the shell. Use the tokens, the card, the map split, the map markers and the Window Shop layout again.
- This part needs no paid service. It does not change the budget of 50 USD each month.

## 2. Scope and method

I read each file in the list fully:

| File | Lines | Bytes | Purpose |
|---|---|---|---|
| `scout/backend/app/web/index.html` | 493 | 26,554 | The page shell: header, tab bar, 17 sections, 3 overlays. |
| `scout/backend/app/web/style.css` | 628 | 44,185 | All styles for the SPA. |
| `scout/backend/app/web/version.json` | 7 | 230 | The UI version, the APK version and the public base URL. |

I read these files for context only:

- Parts of `scout/backend/app/web/app.js` (tab switch, access control, theme, version, hash routes, map start, Window Shop).
- `scout/backend/app/main.py` lines 70-148 (auth gate, cache header, static mount).
- `scout/backend/app/mcp_server.py` lines 301-384 (web file tools).
- Parts of `scout/docker-compose.yml`, `scout/caddy/Caddyfile`, `.gitignore` and `scout/android/app/src/main/java/com/scout/app/MainActivity.kt`.

I did not read `.env` or `CREDENTIALS.local.txt`. I did not use SSH. I did not start or stop a container. I did not change source code.

I did not show the page in a browser. Each statement about a rendered size is an estimate from CSS arithmetic.

Short names such as `index.html`, `style.css` and `app.js` mean the files in `scout/backend/app/web/`.

## 3. Components, quality and verdicts

| # | Component | Location | Purpose | Quality | Verdict |
|---|---|---|---|---|---|
| 1 | Document head and asset loads | `index.html:1-15`, `490-491` | Viewport, icons, font, Leaflet, local CSS and script. | Fair | Rewrite |
| 2 | Header bar | `index.html:19-35`, `style.css:24-37` | Brand, profile button, theme button, health pill. | Fair | Refactor |
| 3 | Tab bar (17 tabs) | `index.html:37-55`, `style.css:38-55`, `599-600` | Primary navigation. | Poor | Rewrite |
| 4 | CAPTCHA banner, overlay and noVNC frame | `index.html:57-77`, `353-357`, `style.css:161-162`, `583-596` | Show a scraper challenge to the user. | Fair | Drop |
| 5 | Dashboard bento grid | `index.html:81-124`, `style.css:104-128`, `180-191`, `288-313` | Counts, weather, AI card, trend chart, lists. | Fair | Refactor |
| 6 | Map tab | `index.html:127-154`, `style.css:96-103`, `247-262`, `377-404`, `412-430` | Leaflet map, 4 layer switches, result list. | Good | Refactor |
| 7 | Window Shop mode | `index.html:131`, `148-152`, `style.css:543-581` | Follow the GPS. Show the 4 nearest houses as large tiles. | Good | Keep |
| 8 | Route tab | `index.html:157-176`, `style.css:406-410` | Route planner with a second map. | Fair | Drop |
| 9 | Listings, Campgrounds and Events tabs | `index.html:179-241`, `style.css:165-169`, `322-342` | Filter bar and card grid for each data type. | Fair | Refactor |
| 10 | News tab | `index.html:294-301`, `style.css:206-228` | News list for each area. | Fair | Refactor |
| 11 | Research, Invest, Neighborhoods and Explore tabs | `index.html:304-338`, `style.css:343-376` | Optional analysis pages behind feature switches. | Fair | Drop |
| 12 | Locations tab | `index.html:258-269`, `style.css:314-320` | Areas that the scrape jobs keep fresh. | Fair | Refactor |
| 13 | Queue tab | `index.html:341-358`, `style.css:238-246` | Scrape job list and manual pull. | Fair | Refactor |
| 14 | Settings tab with 5 sub-tabs | `index.html:361-444`, `style.css:131-146`, `511-515`, `610-628` | Keys, preferences, notifications, users, tokens, roles. | Fair | Refactor |
| 15 | Profile tab | `index.html:272-291`, `style.css:601-609` | Password, two-factor authentication, theme, sign out. | Good | Refactor |
| 16 | Mail tab | `index.html:244-255`, `style.css:442-509`, `517-531` | Three-pane mail client. | Fair | Drop |
| 17 | Automations tab | `index.html:446-456`, `style.css:541` | n8n editor in a frame. | Poor | Drop |
| 18 | Detail modal | `index.html:459-464`, `style.css:263-287` | One shared modal for listing, campground and event details. | Fair | Rewrite |
| 19 | Login overlay | `index.html:467-486`, `style.css:432-440` | Email, password and 2FA code form. | Fair | Refactor |
| 20 | Design tokens and themes | `style.css:1-17`, `index.html:17-18` | Color, radius and shadow variables. Dark and light. | Good | Keep |
| 21 | Base element styles | `style.css:18-95`, `147-153` | Body, buttons, inputs, rows, cards, tags. | Fair | Refactor |
| 22 | Responsive rules | 11 media queries in `style.css` | Collapse grids on narrow screens. | Fair | Rewrite |
| 23 | Registry page styles | `style.css:533-539` | Table and frame for server-defined pages. | Fair | Refactor |
| 24 | Version file and version badge | `version.json`, `index.html:488`, `style.css:155-160` | Show the UI build and the APK version. | Fair | Rewrite |

## 4. Information architecture of the 17 tabs

### 4.1 Tab list

The order below is the order of the buttons in `nav#tabs` (`index.html:38-54`).

| # | Tab | Button line | Section lines | Content | Visible by default | Data that has a position |
|---|---|---|---|---|---|---|
| 1 | Dashboard | 38 | 81-124 | Stat cards, weather strip, Scout AI card, trend chart, listings by area, upcoming events, camp near an event, newest listings | Yes. It is the start tab | Summaries only |
| 2 | Map | 39 | 127-154 | Location search, text search, 4 layer switches, filters, map, result list, Window Shop | Yes | Yes |
| 3 | Route | 40 | 157-176 | Origin, destination, 7 parameters, second map, stop list | Yes | Yes |
| 4 | Listings | 41 | 179-194 | 9 filter fields, card grid | Yes | Yes |
| 5 | Campgrounds | 42 | 197-218 | 7 filter fields, recreation.gov tracker, card grid | Yes | Yes |
| 6 | Events | 43 | 221-241 | 5 filter fields, "Pull events" for a city, card grid | Yes | Yes |
| 7 | News | 44 | 294-301 | Area filter, "Scan now", list | Feature switch `news` | No |
| 8 | Research | 45 | 304-312 | Notes that link to an address or a listing | Feature switch `research` | By link only |
| 9 | Invest | 46 | 315-322 | Listings in rank order by a flip and value score | Feature switch `invest` | Yes |
| 10 | Neighborhoods | 47 | 325-328 | Areas with a score | Feature switch `neighborhoods` | Yes, as areas |
| 11 | Explore | 48 | 331-338 | Family trips in a drive-time radius | Feature switch `explore` | Yes |
| 12 | Locations | 49 | 258-269 | Watch areas with a radius and source switches | Yes | Yes, as circles |
| 13 | Queue | 50 | 341-358 | Manual pull, job list, job log, live browser frame | Yes | No |
| 14 | Settings | 51 | 361-444 | Sub-tabs: Integrations, Preferences, Notifications, Admin, Roles | Yes | No |
| 15 | Mail | 52 | 244-255 | Folders, message list, reading pane, compose, unread badge | Yes | No |
| 16 | Automations | 53 | 446-456 | n8n frame, workflow list | No. The button has `hidden` | No |
| 17 | Profile | 54 | 272-291 | Password, 2FA, access list, theme, sign out | No. The header avatar opens it | No |

The script can add more tabs at run time from the `pages` table (`app.js:2201-2222`). That table is empty, so no such tab shows now.

### 4.2 Groups

The tab bar has no groups. By function, the 17 tabs fall into 5 groups:

| Group | Tabs | Count |
|---|---|---|
| Map views | Map, Route | 2 |
| Data lists | Listings, Campgrounds, Events, News | 4 |
| Analysis | Dashboard, Research, Invest, Neighborhoods, Explore | 5 |
| Operations and administration | Locations, Queue, Settings, Automations | 4 |
| Personal | Mail, Profile | 2 |

### 4.3 How the tab system works

- Each section has the class `tab`. Only the section with the class `active` shows (`style.css:53-54`).
- `activateTab` sets the class and calls the loader for that tab (`app.js:389-413`).
- All 17 sections are in the DOM at load. The page has no router.
- A hash route gives a deep link. The formats are `#tab=<name>&q=<text>` and `#modal=<type>:<id>` (`app.js:1357-1379`).
- A tab click does not change the URL. The browser Back button does not move between tabs.
- A role can hide a tab. The script adds the class `no-access` to the button (`app.js:44-49`, `style.css:600`).
- A feature switch can hide 5 tabs and the AI card. The markup uses the attribute `data-feature` (`index.html:44-48`, `87`).
- A permission can hide a control. The markup uses the attribute `data-perm` (`index.html:87`, `265`, `297`, `306`, `383`, `401`).

### 4.4 Problems in the information architecture

1. The Dashboard is the start view (`index.html:38`, `81`). The target makes the map the primary view.
2. Three data types have two user interfaces each. Listings, campgrounds and events have a tab and a map layer (`index.html:135-137`).
3. The page has two filter sets for listings. One is in the Listings tab (`index.html:180-191`). The script builds the other in `#map-filters` (`index.html:141`).
4. The page has two Leaflet maps: `#leaflet-map` and `#route-map` (`index.html:143`, `173`).
5. The analysis tabs are views of the listing data. Invest is a sort order. Neighborhoods and Explore are area summaries.
6. The theme control is in three places (`index.html:32`, `287`, `391`).
7. Account data is in two places: Settings, Preferences, Account (`index.html:392-393`) and Profile.
8. Notifications are a Settings sub-tab (`index.html:399-404`). They are not a feed.
9. Administration tabs (Locations, Queue, Automations) have the same rank as data tabs.
10. The order of the sections is not the order of the buttons. Mail and Profile are in the middle of the file.

## 5. Design tokens

### 5.1 Token list

The tokens are CSS custom properties. `:root` holds the dark theme (`style.css:1-9`). `body.light` holds the light theme (`style.css:10-16`).

| Token | Dark | Light | Uses in `style.css` |
|---|---|---|---|
| `--bg` | `#0b1220` | `#f5f7fb` | 8 |
| `--panel` | `#141d33` | `#ffffff` | 31 |
| `--panel2` | `#1c2740` | `#eef2f9` | 18 |
| `--panel3` | `#243150` | `#e6ecf6` | 2 |
| `--line` | `#2a3654` | `#e3e8f1` | 70 |
| `--text` | `#eaf0fb` | `#0f1b2d` | 22 |
| `--muted` | `#9aa9c6` | `#5b6b86` | 43 |
| `--accent` | `#3b82f6` | `#1277e1` | 35 |
| `--accent-2` | `#60a5fa` | `#2d6cdf` | 2 |
| `--accent-soft` | accent at 16% | accent at 10% | 14 |
| `--good` | `#22c55e` | same as dark | 5 |
| `--warn` | `#f5b73d` | same as dark | 6 |
| `--bad` | `#ef4444` | same as dark | 14 |
| `--radius` | 16px | same as dark | 11 |
| `--radius-sm` | 10px | same as dark | 10 |
| `--radius-lg` | 20px | same as dark | 0 |
| `--shadow` | two-layer black | two-layer navy | 14 |
| `--shadow-lg` | one-layer black | one-layer navy | 3 |

Facts:

- The stylesheet uses `var(--…)` 308 times. This is good discipline for color.
- An inline script sets the theme class before the first paint (`index.html:17-18`). This prevents a flash of the wrong theme.
- The script stores the theme in `localStorage` under `scout.theme`. It also reads an old key, `scout:theme` (`index.html:18`, `app.js:1699`).
- The default theme is dark. The stylesheet has no `prefers-color-scheme` rule.
- The font is Inter with a system font fallback (`style.css:21`). The base size is 15px with a line height of 1.5 (`style.css:22`).

### 5.2 Gaps in the token set

| Gap | Evidence |
|---|---|
| No type scale | 25 different font sizes from 10.5px to 64px. 7 of them are half-pixel sizes. |
| No spacing scale | Padding and gap values are literal numbers in each rule. |
| No z-index scale | 16 different values from 0 to 6000. |
| Radius tokens are not used everywhere | 12 literal radius values (5px to 999px) exist beside the 3 tokens. |
| No breakpoint set | 8 different widths in 11 media queries. See section 6. |
| Status colors have no light values | `--good`, `--warn` and `--bad` are the same in the two themes. See section 7.3. |
| Colors outside the tokens | 23 literal hex colors and 28 `rgba()` values after line 16. Most are for news categories and map markers. |
| One token is dead | `--radius-lg` has no use. |
| Inline styles | `index.html` has 39 `style` attributes. `app.js` has 52 lines that contain `style="`. |
| Each `button` is a primary button | `style.css:82-85` gives each `button` the accent fill. 7 or more rules must then remove the fill (lines 89, 134, 450, 458, 500, 527, 615). |

## 6. Mobile layout

### 6.1 Facts

- The viewport tag is present. It contains `maximum-scale=1` (`index.html:5`).
- The stylesheet is desktop-first. 10 of the 11 media queries use `max-width`.
- The breakpoint widths are 520, 560, 600, 640, 760, 900, 901 and 1000 pixels.
- The tab bar is one row that scrolls sideways. The scrollbar is hidden (`style.css:39`, `43`).
- The header and the tab bar are sticky (`style.css:28`, `41`). The tab bar uses a literal offset of 50px.
- The stylesheet has no `env(safe-area-inset-…)` rule. The viewport tag has no `viewport-fit=cover`.
- The page has no web app manifest and no service worker. The touch icon is an SVG file (`index.html:9`).
- The Window Shop rules use `100dvh` and `42dvh` (`style.css:547-548`). All other full-height rules use `vh`.

### 6.2 Behavior of each layout on a phone

| Layout | Rule | Behavior on a narrow screen |
|---|---|---|
| Tab bar | `style.css:38-43` | About 4 of 15 visible tabs fit on a 390px screen (estimate). No mark shows that more tabs exist. |
| Dashboard bento | `style.css:124-128` | One column below 1000px. Eight tiles stack. |
| Map split | `style.css:400-404` | One column below 900px. The map is 55vh high. The result list is below the map and the page scrolls. |
| Map toolbars | `index.html:128-141` | Two toolbar rows and the filter rows are above the map. The map starts far down the screen (estimate). |
| Card grids | `style.css:323-325` | 3 columns, then 2 below 900px, then 1 below 600px. |
| Map result cards | `style.css:378`, `384` | 2 columns, then 1 below 520px. |
| Mail | `style.css:446`, `509` | One column below 900px. The reading pane is below a list that can be 76vh high. |
| Roles editor | `style.css:612-613`, `625` | One column below 760px. Permission rows stack below 560px. |
| Detail modal | `style.css:266-269` | A centered card with a 300px photo. It is not a bottom sheet. |
| Window Shop | `style.css:544-555` | The header and the tab bar hide. The map takes 42% of the height. A 2 by 2 tile grid takes the remainder. |

### 6.3 Problems for a phone and for an iPhone app

1. The tab bar does not work as phone navigation. A thumb cannot touch the top of a tall screen easily, and most tabs are hidden.
2. Literal offsets are fragile. `top: 50px` (`style.css:41`) and `calc(100vh - 110px)` (`style.css:393`) assume a header and tab bar height. The header is about 52px to 57px high (estimate).
3. `vh` units include the area behind the browser toolbar on a phone. Use `dvh`, as the Window Shop rules do.
4. The page has no safe-area padding. The version badge and the toast stay at the bottom of the screen (`style.css:155-156`, `234`). In a full-screen web view, the iPhone home indicator can cover them.
5. Input text is 14px (`style.css:77`). iOS Safari zooms the page when an input smaller than 16px gets focus. This is known browser behavior, not a fact from the code. `maximum-scale=1` hides the problem now.
6. Many touch targets are smaller than 44px. Examples: tab buttons, about 33px to 37px high (`style.css:44-48`). Chips, about 24px to 28px (`style.css:316-318`). The modal close button, 32px (`style.css:270-271`). These heights are estimates.
7. iOS does not use an SVG touch icon. This is known platform behavior. The home screen icon needs a PNG file.
8. Window Shop calls the Fullscreen API (`app.js:1605`). The iPhone does not support that API for a page. This is known platform behavior. The CSS already hides the header, so the mode can work without it.

## 7. Accessibility

### 7.1 Facts from the markup

- `<html lang="en">` is present (`index.html:2`).
- `index.html` has 3 ARIA attributes: `aria-hidden` on 2 logos and `aria-label` on the modal close button (lines 21, 461, 470).
- The page has no `role` attribute.
- The page has 24 headings. All are `h3`. The page has no `h1` and no `h2`.
- The page has 71 form controls. 47 are in a `label` element. 24 have a placeholder only, or nothing.
- The 24 controls without a label are at these lines of `index.html`:
  - Dashboard: 91, 102, 108.
  - Map: 129, 132.
  - Listings, Campgrounds, Events: 181, 199, 200, 211, 223, 224, 225, 234.
  - Locations, Invest, Queue: 260, 317, 343, 344.
  - Settings: 382, 423, 424, 433.
  - Login: 480, 481, 482.
- The login inputs have the standard `autocomplete` values (`index.html:480-482`). A password manager can fill them.

### 7.2 Problems in structure and keyboard use

1. The tab bar has no tab semantics. It has no `tablist`, `tab` or `tabpanel` role and no `aria-selected` state (`index.html:37-55`).
2. The 3 overlays have no dialog semantics. `#captcha-modal`, `#modal` and `#login-overlay` have no `role="dialog"` and no `aria-modal` (`index.html:66`, `459`, `467`).
3. No overlay holds the keyboard focus. The Escape key closes Window Shop only (`app.js:1696`).
4. Three icon-only buttons have a `title` and no `aria-label` (`index.html:31`, `32`, `149`).
5. The icons are emoji characters in 10 or more places (for example `index.html:31`, `32`, `58`, `69`, `131`, `246`). A screen reader says the emoji name.
6. Status text has no live region. Examples: `#health`, `#login-err`, `#mail-status` (`index.html:33`, `484`, `248`).
7. The focus ring for a button is `--accent-soft` (`style.css:88`). Its contrast with the page is 1.21:1 in dark and 1.14:1 in light. The minimum is 3:1.
8. Many clickable items are `span` or `div` elements. `.tile-title` and the autocomplete options cannot get keyboard focus (`style.css:178-179`, `264-265`).
9. `maximum-scale=1` stops pinch zoom in an Android WebView (`index.html:5`).
10. The stylesheet has no `prefers-reduced-motion` rule. Two animations run without end (`style.css:258-262`, `425-430`).
11. The noVNC frame in the Queue tab has no `title` (`index.html:355`).

### 7.3 Color contrast

I computed each ratio with the WCAG 2 formula from the token values. The minimum for body text is 4.5:1.

| Pair | Dark | Light | Result |
|---|---|---|---|
| `--text` on `--bg` | 16.37 | 16.12 | Pass |
| `--muted` on `--panel` | 7.07 | 5.40 | Pass |
| `--muted` on `--panel2` | 6.27 | 4.81 | Pass |
| `--accent` text on `--panel` | 4.56 | 4.42 | Pass in dark. Fail in light |
| White text on `--accent` (each primary button) | 3.68 | 4.42 | Fail in the two themes |
| White text on `--bad` | 3.76 | 3.76 | Fail |
| `--good` text on `--panel2` (status pill, "done" tag) | 6.52 | 2.03 | Fail in light |
| `--warn` text on `--panel2` ("running" tag) | 8.29 | 1.60 | Fail in light |
| `--bad` text on `--panel` | 4.45 | 3.76 | Fail |
| `--text` on the CAPTCHA banner fill `#3a2f10` | 11.52 | 1.31 | Fail in light. The text is not readable |
| Version badge text, with its opacity of 0.6 | 3.54 | 1.13 | Fail |
| Dark text on the Invest score badges | 6.91 to 8.79 | same | Pass |

The dark theme passes for body text. The light theme has less care. The Invest badge comment shows that the author checked contrast there (`style.css:347`, `350`).

## 8. External scripts, fonts and assets

### 8.1 Third-party loads in `index.html`

| Line | Tag | URL | Version pin | Integrity hash |
|---|---|---|---|---|
| 10 | `link rel="preconnect"` | `https://fonts.googleapis.com` | not applicable | not applicable |
| 11 | `link rel="preconnect"` | `https://fonts.gstatic.com` | not applicable | not applicable |
| 12 | `link rel="stylesheet"` | `https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap` | none | none |
| 13 | `link rel="stylesheet"` | `https://unpkg.com/leaflet@1.9.4/dist/leaflet.css` | exact, 1.9.4 | none |
| 490 | `script` | `https://unpkg.com/leaflet@1.9.4/dist/leaflet.js` | exact, 1.9.4 | none |

The Google stylesheet then loads Inter font files from `fonts.gstatic.com`. The Leaflet stylesheet can load marker images from `unpkg.com`. The route map uses default markers (`app.js:1324-1325`).

### 8.2 Local loads

| Line | File |
|---|---|
| 8, 9 | `/ui/favicon.svg` (icon and touch icon) |
| 14 | `/ui/style.css?v=2026.09.10.1` |
| 491 | `/ui/app.js?v=2026.09.10.1` |

### 8.3 Facts

- External scripts: 1 (Leaflet). External stylesheets: 2. External font families: 1 (Inter, 5 weights).
- The page has no icon font. The script draws inline SVG icons into `[data-ic]` elements (`index.html:89`, `app.js:165-170`).
- The stylesheet asks for font weights 450 and 650 (`style.css:226`, `479`, `483`). The page does not load those weights.
- The backend sets `Cache-Control: no-cache, must-revalidate` for the HTML, CSS, script and JSON files (`main.py:129-143`). The `?v=` strings are then not necessary.
- The backend sends no Content-Security-Policy header. I found none in the backend code.
- The stylesheet uses `color-mix()` 15 times, `:has()` 1 time and `dvh` 2 times. These need a recent browser. An iPhone needs iOS 16.2 or later for `color-mix()`. This is known browser support data, not a fact from the code.

## 9. Defects

Severity levels: high, medium, low.

### 9.1 Security

| ID | Severity | Location | Defect |
|---|---|---|---|
| S1 | High | `mcp_server.py:325-354`, `docker-compose.yml:78` | The MCP tool `write_web_file` can replace `index.html`, `app.js` and `style.css` on the live server. Each token with the `mcp` scope can call it. A changed script runs in the browser session of the administrator. This tool is outside this part, but it targets these files. Do not keep it when AI clients get public access. |
| S2 | Medium | `index.html:13`, `490` | The Leaflet stylesheet and script come from unpkg.com with no `integrity` attribute. The script has full access to the app origin. |
| S3 | Medium | `index.html` (whole file), `main.py` | No Content-Security-Policy exists. The inline script (`index.html:17-18`) and the inline handlers that `app.js` writes prevent a strict policy without a rewrite. |
| S4 | Medium | `index.html:73-74`, `355` | The two CAPTCHA frames have no `sandbox` attribute. The default noVNC URL is a path on the app origin (`docker-compose.yml:93`). Content from the scraper container then runs with the origin of the SPA. |
| S5 | Low | `version.json:1-7`, `main.py:100`, `147-148` | The `/ui` path needs no login. Each visitor can read the version file and download the APK files. The web directory in this working copy holds 5 APK files (29.5 MB). |
| S6 | Low | `index.html:60`, `450` | Two links use `target="_blank"` with no `rel="noopener noreferrer"`. Current browsers add `noopener` by default. This is known browser behavior. |
| S7 | Low | `docker-compose.yml:93`, `scout/caddy/Caddyfile` | The CAPTCHA capability path is in two files in the repository. The path is the only credential for the live scraper browser. This report does not print it. |

### 9.2 Correctness and layout

| ID | Severity | Location | Defect |
|---|---|---|---|
| L1 | Medium | `style.css:161` | The banner fill is a literal dark color. In the light theme, the CAPTCHA banner text has a contrast of 1.31:1. |
| L2 | Medium | `style.css:41`, `393` | The sticky offset (50px) and the map height (`100vh - 110px`) are literal numbers. `main` adds 18px of padding (`style.css:52`). The full-height map page can then scroll by about 30px (estimate). |
| L3 | Low | `style.css:155-160` | The version badge has a literal dark fill and an opacity of 0.6. It stays above the page content at the bottom right. |
| L4 | Low | `index.html:6` | `theme-color` is the dark color. No code changes it for the light theme. |
| L5 | Low | `index.html:9` | The touch icon is an SVG file. An iPhone home screen needs a PNG file. |
| L6 | Low | `index.html:12`, `style.css:226`, `479`, `483` | Font weights 450 and 650 are not in the font request. |
| L7 | Low | `index.html:14`, `491`, `version.json:4` | The UI version is in three places. A person must change each one by hand. |
| L8 | Low | `index.html:57`, `66`, `309`, `459` and others | The markup hides elements in two ways: `style="display:none"` and the `hidden` attribute. `style.css:599` exists to repair the second way. |
| L9 | Low | `index.html:44-45` | The News and Research tabs have a feature switch. The Settings feature list has no row for them (`app.js:1716-1717`). |
| L10 | Low | `style.css:154`, `17` | Map popups have dark text on the white Leaflet default. They do not follow the dark theme. |
| L11 | Low | `style.css:464`, `509` | On a phone, the mail reading pane is below a message list of up to 76vh. |

### 9.3 Accessibility

Section 7 gives the details. The defects with the most effect are:

| ID | Severity | Location | Defect |
|---|---|---|---|
| A1 | Medium | `index.html:5` | `maximum-scale=1` stops zoom. |
| A2 | Medium | `index.html:37-55` | The tab bar has no tab semantics. |
| A3 | Medium | `index.html:66`, `459`, `467` | The overlays have no dialog semantics, no focus hold and no Escape key. |
| A4 | Medium | 24 lines, see section 7.1 | 24 form controls have no label. |
| A5 | Medium | `style.css:88` | The button focus ring has a contrast of 1.21:1 or less. |
| A6 | Medium | `style.css:82`, `36`, `201-203` | White text on the accent fill fails. Status colors fail in the light theme. |
| A7 | Low | `style.css` (whole file) | No `prefers-reduced-motion` rule and no `prefers-color-scheme` rule. |
| A8 | Low | `index.html` (whole file) | 24 `h3` headings, no `h1`, no `h2`. |

### 9.4 Dead code

| ID | Location | Item |
|---|---|---|
| X1 | `style.css:72` | `.mono` has no use in `index.html` or `app.js`. |
| X2 | `style.css:91` | `button.danger` has no use. The script uses `.link-danger`. |
| X3 | `style.css:151` | `.tag.oh` has no use. |
| X4 | `style.css:170-171` | `.two-col` has no use. |
| X5 | `style.css:6` | `--radius-lg` has no use. |
| X6 | `style.css:96-97` | Line 247 replaces the height and the minimum height from this rule. |
| X7 | `style.css:17` | Line 154 sets the same popup color for the two themes. |
| X8 | `style.css:51` | The rule sets the same color as line 50. |
| X9 | `style.css:127` | `grid-row: auto` has no effect. No earlier rule sets `grid-row`. |
| X10 | `style.css:330`, `344` | `.zcard-img` has two rule blocks. |
| X11 | `style.css:208` | `var(--panel, var(--bg))` has a fallback that cannot apply. |
| X12 | `index.html:343` | The `#s-site` select has one option. No script reads it. |
| X13 | `index.html:54` | The id `profile-tab` has no use. The button stays hidden and exists only for `activateTab`. |
| X14 | `index.html:18`, `app.js:1699` | The old theme key `scout:theme` is still read. |
| X15 | `style.css:533-539`, `541` | The registry page styles and the n8n frame style serve features that have no data or that the owner removes. |
| X16 | `web/scout-1.2.apk` to `scout-1.5.apk`, `scout.apk` | 5 APK files are in the web directory. `scout.apk` and `scout-1.5.apk` have the same size. Git ignores them (`.gitignore:34`). |

### 9.5 Idaho and tool assumptions in the shell

| Location | Text |
|---|---|
| `index.html:317` | Placeholder "filter area (e.g. Meridian)". |
| `index.html:326` | Hint "Treasure-Valley areas scored on…". |
| `index.html:344` | Default value "Boise, ID" for a manual scrape. |
| `index.html:343` | "Redfin scrape" is the only scrape source. |
| `index.html:430`, `439` | The token form names n8n and has an `n8n` scope. |
| `index.html:446-456` | The Automations section is for n8n only. |
| `app.js:945` (context) | The map starts at 43.6, -116.35, which is the Boise area. |

## 10. Outbound network requests

### 10.1 Requests from the server

None. The backend only serves the three files. This part adds no traffic from the server at the home address.

### 10.2 Third-party requests from the user's device

Each request below leaves from the device that shows the page. The request uses the home IP address only when that device is on the home network. Volumes are estimates for two users.

| Target | Location | Purpose | Volume (estimate) |
|---|---|---|---|
| `fonts.googleapis.com` | `index.html:12` | Font stylesheet | 1 for each page load without a cache entry. Fewer than 10 each day |
| `fonts.gstatic.com` | From the Google stylesheet | Inter font files | 1 or 2 files for each device, then from the browser cache |
| `unpkg.com` | `index.html:13` | Leaflet stylesheet | 1 for each device, then from the browser cache |
| `unpkg.com` | `index.html:490` | Leaflet script | 1 for each device, then from the browser cache |
| `unpkg.com` | From the Leaflet stylesheet | Marker and control images | 0 to 3 files. Only the route map uses default markers |

Risk to the home IP address: none. These are public content networks and the volume is very small.

Privacy: Google and unpkg see the device IP address and the app host name in the `Referer` header.

Availability: the map cannot start when unpkg.com does not answer. The page has no local copy of Leaflet.

### 10.3 Same-origin requests

| Target | Location | Purpose | Volume (estimate) |
|---|---|---|---|
| `/ui/style.css`, `/ui/app.js`, `/ui/favicon.svg` | `index.html:8`, `14`, `491` | Local assets | 3 conditional requests for each page load |
| `/ui/version.json` | `app.js:448` | Version badge | 1 for each page load, with `cache: no-store` |

These requests go to the home server through the Cloudflare Tunnel. They are inbound traffic.

### 10.4 Related client requests in `app.js` (not in this part)

The shell layout causes these requests. The `app.js` report owns the details.

| Target | Location | From the home IP address | Note |
|---|---|---|---|
| `tile.openstreetmap.org` | `app.js:946`, `1256` | Only when the device is at home | Public tile server. No key and no cost. A map view loads about 12 to 30 tiles (estimate). Window Shop loads more during a drive, from the phone network |
| `router.project-osrm.org` | `app.js:1275` | Only when the device is at home | Public demonstration router. It goes away with the route planner |
| Redfin and Zillow image hosts | `app.js:195` and others | Only when the device is at home | Each listing card loads its photo directly. A card grid can load tens of photos for each view (estimate) |

The photo loads are the only item here with a possible effect on the home IP reputation. The rebuild can serve photos from its own store or through a proxy.

## 11. Proposal: a map-first layout

This section is a proposal. It follows the owner's request of 2026-11-14.

### 11.1 Destinations

The proposal has 5 destinations in place of 17 tabs.

| # | Destination | Content | Phone navigation |
|---|---|---|---|
| 1 | Map | The start view. All data that has a position, as layers. Result list. Detail panel. Drive mode. | Bottom bar item 1 |
| 2 | Feed | News, alerts, new listings, price changes, new events, in time order. | Bottom bar item 2 |
| 3 | Compare | Boise and Salt Lake City side by side: counts, median price, trend chart, listings by area. | Bottom bar item 3 |
| 4 | Data | The raw data explorer for all tables. The job list. | In "More" |
| 5 | Settings | Account, areas, AI connections and tokens, users. | In "More" |

### 11.2 Where each current tab goes

| Current tab | Proposal | Reason |
|---|---|---|
| Dashboard | Merge. Counts and trends go to Compare. "Newest listings" and "Upcoming events" go to Feed. Drop the AI card. | The map becomes the start view. The AI access moves to Claude and Gemini through MCP. |
| Map | Becomes the shell. | Target item 4. |
| Route | Drop the planner. Keep Window Shop as the Drive mode of the map. | Owner's request. |
| Listings | Merge into the Map as the Listings layer and the result list. | One filter set, one card. |
| Campgrounds | Merge into the Map as a layer. | Owner's request. |
| Events | Merge into the Map as a layer with a date filter. | Owner's request. |
| News | Move to Feed. | Owner's request. News has no useful position. |
| Research | Drop the tab. A note field on a record in the detail panel can replace it. | The `research_items` table is empty. |
| Invest | Merge into the Map as a sort order and a score badge on the listing card. | It is a view of the listing data. |
| Neighborhoods | Drop for the first release. An area layer can come later. | The scores are for the Treasure Valley only. |
| Explore | Drop. The campground, event and weather layers together give the same answer. | The owner's scope does not name it. |
| Locations | Merge. A region switch on the map (Boise, Salt Lake City). An "Areas" list in Settings. | Two regions remain after the Idaho data stops. |
| Queue | Merge into Data as the job table. | It is an administration view. |
| Settings | Keep with fewer sub-tabs. | Roles and feature switches become simpler for two users. |
| Mail | Drop from the app, if the owner selects a full mailbox service. | A full mailbox works with the standard mail apps on each phone. |
| Automations | Drop. | The owner removes n8n. |
| Profile | Merge into Settings as "Account". | One place for account data. |

Result: 9 tabs merge, 6 tabs go away, 2 tabs stay as destinations (Map and Settings). Feed, Compare and Data are new destinations that take the merged content.

### 11.3 Map layers

| Layer | Source today | State |
|---|---|---|
| Listings | `#lyr-re` (`index.html:135`) | Exists |
| Price heatmap | `#lyr-heat` (`index.html:138`) | Exists |
| Campgrounds | `#lyr-camp` (`index.html:136`) | Exists |
| Events | `#lyr-events` (`index.html:137`) | Exists |
| Restaurants, coffee shops, wineries, breweries, shopping, entertainment | none | New. One "Places" layer group with a category filter |
| Watch areas | Locations tab | New as a layer. Optional |

### 11.4 Layout

Desktop:

- The map fills the viewport. The current rule at `style.css:391-399` already does this for the Map tab.
- A layer and filter rail is on the left. The result list is on the right, as it is now (470px).
- A detail panel opens over the result list. It replaces the centered modal.

Phone:

- The map fills the screen.
- A bottom sheet with three heights (low, half, full) holds the result list and the details.
- A row of layer chips is at the top. The existing `.chip` style fits (`style.css:316-320`).
- A bottom bar holds 3 or 4 items. It has safe-area padding for the iPhone.
- The Drive mode uses the Window Shop layout: map above, 4 large tiles below.

Routes:

- Each view has a URL. Example: region, layers, filters and the selected record.
- The current hash routes (`#tab=`, `#modal=`) show the need. Notifications and the Android app use them (`MainActivity.kt:86-94`).
- An AI client can then give the user a link that opens one map view.

## 12. Reasons for the verdicts

| Component | Verdict | Reason |
|---|---|---|
| Document head and asset loads | Rewrite | Bundle Leaflet (or a different map library) and the font locally. Add a manifest, PNG icons, a CSP and safe-area support. |
| Header bar | Refactor | A map-first layout needs a thin bar or no bar. The health pill is for administration only. |
| Tab bar | Rewrite | 17 flat tabs do not fit the target. A bottom bar with 3 or 4 items fits two phone apps. |
| CAPTCHA banner, overlay, frame | Drop | The home scraper must not meet challenges again. If a relay stays, put it on a different origin with a sandbox. |
| Dashboard | Refactor | The tiles are useful for the comparison of Boise and Salt Lake City. The start position changes. |
| Map tab | Refactor | The split layout and the markers fit the target. The toolbars need a new design. |
| Window Shop | Keep | The owner wants it. The CSS is separate and uses `dvh`. Port it with small changes. |
| Route tab | Drop | Owner's request. |
| Listings, Campgrounds, Events tabs | Refactor | Keep the card and the filter fields. Remove the separate tabs. |
| News tab | Refactor | Keep the tile. Move it to the Feed. |
| Research, Invest, Neighborhoods, Explore | Drop | The owner's scope does not name them. The Invest badge can stay as a sort option. |
| Locations tab | Refactor | Two regions replace 10 Idaho locations. The management list moves to Settings. |
| Queue tab | Refactor | The job list moves to Data. |
| Settings | Refactor | Remove the n8n scope and the feature switches. Add AI connection management. |
| Profile | Refactor | The markup is clean. Merge it into Settings. |
| Mail tab | Drop | Condition: the owner selects a full mailbox service. If not, rewrite it for a phone. |
| Automations tab | Drop | Owner's request. |
| Detail modal | Rewrite | The target needs a panel or a bottom sheet with dialog semantics and a URL. |
| Login overlay | Refactor | Keep the fields and the `autocomplete` values. A public MCP server with OAuth needs a real login page. |
| Design tokens | Keep | Clear names, two themes, 308 uses. Add scales for type, space and z-index. Add light values for status colors. |
| Base element styles | Refactor | Make the neutral button the default. Add a focus ring that people can see. |
| Responsive rules | Rewrite | Write phone-first rules with one breakpoint set. |
| Registry page styles | Refactor | The table style is a start for the data explorer. Drop the frame style. |
| Version file and badge | Rewrite | Make the file at build time. Remove the APK fields when the apps come from a store or TestFlight. |

## 13. Code and ideas to use again

Code:

1. The token block for the two themes (`style.css:1-16`).
2. The theme script that runs before the first paint (`index.html:17-18`).
3. The map split and the full-viewport map rule (`style.css:386-404`).
4. The Window Shop markup and styles (`index.html:148-152`, `style.css:543-581`).
5. The `.zcard` card with its fallback for a record with no photo (`style.css:322-342`).
6. The map markers: price chip, cluster bubble, position dot, selection ring, heat legend (`style.css:98-103`, `256-262`, `412-430`).
7. The bento grid with named areas (`style.css:104-128`), for the Compare view.
8. The weather strip (`style.css:299-313`).
9. The news tile and its category colors (`style.css:206-228`), for the Feed.
10. The chip style (`style.css:316-320`), for layer and category switches.
11. The role permission matrix (`style.css:612-628`).
12. The table style `.pg-table` (`style.css:533-538`), as a start for the data explorer.
13. The login form fields with `autocomplete` values (`index.html:480-482`).
14. The rule `[hidden] { display: none !important; }` (`style.css:599`).

Ideas:

1. Access control in the markup with `data-perm` and `data-feature` attributes.
2. Inline SVG icons from a `data-ic` attribute, with no icon font.
3. Deep links for a tab, a filter and a record.
4. A version file that the page and the apps can read.
5. The filter field lists for listings, campgrounds and events. They are the requirements for the new filter panel.
6. A sandboxed frame for HTML mail (`style.css:504`, `app.js:2104`), if a mail view stays.
7. The Invest comment about dark text on each badge fill (`style.css:347`). Apply the same check to each new color pair.

## 14. Risks for the rebuild

1. The live files can be different from the repository. The web directory is a bind mount (`docker-compose.yml:78`). The MCP tool can write to it. `scout/PROGRESS.md:11` describes a copy by `docker cp`. Compare the two before the repository becomes the reference.
2. `app.js` depends on 209 element ids in `index.html`. No component boundary exists. A change to the shell breaks the script. Rewrite the two together.
3. The Android APK loads `/ui/` in a WebView. It uses the `ScoutNative` bridge and the hash routes (`MainActivity.kt:86-94`, `193`). A new URL or route format breaks each installed APK.
4. The shell is not ready for an iPhone app. It has no safe-area rules, no PNG icon, no manifest, 14px inputs and `vh` heights.
5. The page depends on two content networks at each cold start. A native app that starts with no network shows no map.
6. A Content-Security-Policy needs a rewrite of the inline script and of the handlers that `app.js` writes as HTML strings.
7. Listing cards load photos directly from Redfin and Zillow hosts. At home, these loads use the home IP address. A map-first view with a photo list makes more loads, not fewer.
8. Leaflet draws each marker as a DOM element. The table has 13,132 listings now. The Salt Lake City area adds more rows. The count is unknown. Test the map library with the full data before the design is final.
9. The public OpenStreetMap tile server has a usage policy. It may not be an acceptable tile source for two store apps. The research report must select the tile source and give the cost.
10. The raster tiles are light. In the dark theme the map is a bright area. A map-first app needs a map style for each theme.
11. The permission catalog has one key for each current tab (`app.js:32-35`). A merge of tabs makes keys such as `route:view` and `invest:view` obsolete. The roles in the database need a migration.
12. The feature switches `news`, `research`, `invest`, `neighborhoods`, `explore` and `ai` have no use after the merge. Remove them from `app_settings`.
13. The Fullscreen API call in Window Shop may not work on an iPhone. Test the Drive mode on the iPhone early.
14. The light theme has contrast failures. If the rebuild copies the tokens with no change, it copies the failures.

## 15. Open questions

1. Are the live web files on the server the same as the files in the repository? I could not check this without SSH.
2. Does the Mail tab stay in the app after the owner selects a full mailbox service?
3. Do Invest, Neighborhoods, Explore and Research stay as features? The owner's request does not name them.
4. Is the Scout AI card on the Dashboard necessary when Claude and Gemini connect through MCP?
5. Does the rebuild keep a CAPTCHA relay? If yes, which origin serves it?
6. Is Compare a separate destination, or a panel on the map?
7. Which theme is the default? Must the app follow the system setting?
8. Does the member role see the Data and Settings destinations?
9. Must the installed Android APK continue to work during the change to the new shell?
10. Which screen sizes must the Drive mode support: phone only, or also a car screen?

## 16. Checks that I ran

- I counted lines and bytes with `wc`.
- I compared each CSS class and id with `index.html` and `app.js` by script. Result: 252 classes, 14 ids in CSS, 209 ids in HTML. Section 9.4 lists the items with no use.
- I checked by `grep` that the script builds the `cat-*` classes, the `loc-s-*` ids and the `at-*` ids at run time. They are not dead.
- I computed the contrast ratios with the WCAG 2 relative luminance formula.
- I parsed `index.html` to count the form controls with no `label` parent, `aria-label` or `title`.
- I counted media queries, font sizes, z-index values, radius values and literal colors by script.
- I read the git log for the three files. The last change to each one is commit `5ec84ac` of 2026-09-10. The version strings agree in all three places.
- I did not run the app. I did not test on a device or with a screen reader.
