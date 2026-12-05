// Test helpers: API answers, network guard, CSP violation record, map waits.
// No test sends a request to a host outside the test server. The guard aborts each other request.
import { expect, type BrowserContext, type Locator, type Page, type Route } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const HERE = fileURLToPath(new URL('.', import.meta.url));
const STATIC_MAP = fileURLToPath(new URL('../static/map/', import.meta.url));
export const OFM = 'tiles.openfreemap.org';
export const PORTAL_PAGE = 'https://www.redfin.com/UT/Salt-Lake-City/1-Test-St-84101/home/1234567';
export const PORTAL_IMAGE = 'https://photos.zillowstatic.com/fp/abc123-p_e.jpg';

export const USER = { id: 1, username: 'owner', display_name: 'Owner', role: 'admin', totp_enrolled: true };

// Listings near Salt Lake City. Rows 1 and 3 show. Row 2 is out of band and must stay hidden.
export const LISTINGS = {
	type: 'FeatureCollection',
	features: [
		{
			type: 'Feature',
			id: 1,
			geometry: { type: 'Point', coordinates: [-111.88, 40.76] },
			properties: { list_price: 450000, status: 'unknown', in_band: true, price_known: true, legacy: true, data_note: 'data from before 2026-11-03', source: 'legacy_v1' }
		},
		{
			type: 'Feature',
			id: 2,
			geometry: { type: 'Point', coordinates: [-111.95, 40.7] },
			properties: { list_price: 2500000, status: 'unknown', in_band: false, price_known: true, legacy: true, data_note: 'data from before 2026-11-03', source: 'legacy_v1' }
		},
		{
			type: 'Feature',
			id: 3,
			geometry: { type: 'Point', coordinates: [-111.7, 40.6] },
			properties: { list_price: null, status: 'unknown', in_band: null, price_known: false, legacy: true, data_note: 'data from before 2026-11-03', source: 'legacy_v1' }
		}
	]
};

export const CAMPGROUNDS = {
	type: 'FeatureCollection',
	features: [
		{
			type: 'Feature',
			id: 10,
			geometry: { type: 'Point', coordinates: [-111.84, 40.66] },
			properties: { name: 'Test Campground', category: 'campground', status: 'open', city: 'Brighton', state: 'UT', website: 'https://example.org/camp', legacy: true }
		}
	]
};

const LISTING_DETAIL = {
	id: 1,
	lat: 40.76,
	lon: -111.88,
	address_line: '1 Test St',
	city: 'Salt Lake City',
	state: 'UT',
	postal_code: '84101',
	status: 'unknown',
	list_price: 450000,
	beds: 3,
	baths: 2,
	sqft: 1800,
	in_band: true,
	price_known: true,
	source: 'legacy_v1',
	legacy: true,
	data_note: 'data from before 2026-11-03',
	events: [{ at: '2026-10-01T00:00:00Z', kind: 'listed', price: 450000, status: 'active', source: 'legacy_v1' }]
};

const CATALOG = {
	schemas: ['core', 'raw', 'jobs', 'ops', 'ref'],
	tables: [{ schema: 'core', name: 'listing', kind: 'table', label: null, comment: 'Listings.', estimated_rows: 2, primary_key: ['id'] }]
};

const TABLE = {
	...CATALOG.tables[0],
	columns: [
		{ name: 'id', type: 'bigint', kind: 'number', comment: null, sortable: true },
		{ name: 'address_line', type: 'text', kind: 'text', comment: null, sortable: true },
		{ name: 'source_url', type: 'text', kind: 'text', comment: 'Portal page URL', sortable: false },
		{ name: 'raw', type: 'jsonb', kind: 'json', comment: null, sortable: false }
	]
};

const ROWS = {
	rows: [
		{ id: 1, address_line: '1 Test St', source_url: PORTAL_PAGE, raw: { photo: PORTAL_IMAGE, url: PORTAL_PAGE } },
		{ id: 2, address_line: '<img src=x onerror=alert(1)>', source_url: PORTAL_IMAGE, raw: null }
	],
	next_cursor: null,
	limit: 100
};

/** An AiR spend answer (AIR-PLAN 3.5). */
export const SPEND = { cap_usd: 100, spent_usd: 12.5, reserved_usd: 0, period_start: '2026-11-01', resets_on: '2026-12-01', paused: false };

export interface ApiOptions {
	signedIn?: boolean;
	listings?: unknown;
}

/** Answer each /api/ request in the browser. Record the change requests. */
export async function mockApi(ctx: BrowserContext, opts: ApiOptions = {}) {
	const state = { signedIn: opts.signedIn ?? true, posts: [] as { path: string; csrf: string | null }[] };
	await ctx.route(/\/api\//, async (route: Route) => {
		const url = new URL(route.request().url());
		const path = url.pathname;
		const method = route.request().method();
		const json = (status: number, body: unknown) =>
			route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
		if (method === 'POST') state.posts.push({ path, csrf: route.request().headers()['x-csrf-token'] ?? null });
		if (path === '/api/auth/login') return json(200, { next: 'totp', csrf_token: 'c1' });
		if (path === '/api/auth/totp') {
			state.signedIn = true;
			return json(200, { next: 'done', csrf_token: 'c2', user: USER });
		}
		if (!state.signedIn) return json(401, { detail: 'Log in first. The request has no valid session.' });
		if (path === '/api/auth/me') return json(200, USER);
		if (path === '/api/auth/sessions')
			return json(200, {
				sessions: [
					{ id: 7, device_label: 'Mac', created_at: '2026-11-14T10:00:00Z', last_seen_at: '2026-11-14T11:00:00Z', current: true },
					{ id: 8, device_label: 'iPhone', created_at: '2026-11-13T10:00:00Z', last_seen_at: '2026-11-13T11:00:00Z', current: false }
				]
			});
		if (path.startsWith('/api/auth/sessions/') && method === 'POST') return json(200, { status: 'revoked' });
		if (path === '/api/auth/logout') {
			state.signedIn = false;
			return json(200, { status: 'logged_out' });
		}
		if (path === '/api/listings.geojson') return json(200, opts.listings ?? LISTINGS);
		if (path === '/api/places.geojson') return json(200, CAMPGROUNDS);
		if (path === '/api/files') return json(200, { files: [] });
		if (path === '/api/prefs') return json(200, { prefs: {} });
		if (path.startsWith('/api/prefs/') && method === 'PUT') return json(200, { key: path.slice(11), value: null });
		if (path === '/api/notifications') return json(200, { items: [], unread_count: 0 });
		if (path === '/api/notifications/read') return json(200, { unread_count: 0 });
		if (path === '/api/air/spend') return json(200, SPEND);
		if (path === '/api/listings/1') return json(200, LISTING_DETAIL);
		if (path === '/api/explorer/catalog') return json(200, CATALOG);
		if (path === '/api/explorer/tables/core/listing') return json(200, TABLE);
		if (path === '/api/explorer/tables/core/listing/rows') return json(200, ROWS);
		return json(404, { detail: 'No mock for this path.' });
	});
	return state;
}

export type OfmMode = 'mock' | 'block' | 'tiles-fail';

/** Network guard. App origin: pass. OpenFreeMap: mock or block. Each other host: abort and record. */
export async function guardNetwork(ctx: BrowserContext, baseURL: string, ofm: OfmMode) {
	const app = new URL(baseURL).host;
	const record = { hosts: new Set<string>(), external: [] as string[], ofm: [] as string[] };
	const tile = readFileSync(HERE + '.out/omt-tile.mvt');
	ctx.on('request', (req) => {
		const u = new URL(req.url());
		if (u.protocol === 'http:' || u.protocol === 'https:') record.hosts.add(u.host);
	});
	// Playwright checks the last route first. This catch-all route is the first, so it is checked last.
	await ctx.route('**/*', async (route) => {
		const u = new URL(route.request().url());
		if (u.host === app) return route.fallback();
		if (u.host !== OFM) {
			record.external.push(u.href);
			return route.abort('blockedbyclient');
		}
		record.ofm.push(u.pathname);
		if (ofm === 'block') return route.abort('connectionrefused');
		if (u.pathname === '/styles/liberty') return route.fulfill({ contentType: 'application/json', body: JSON.stringify(ofmStyle()) });
		if (u.pathname.startsWith('/planet/')) {
			if (ofm === 'tiles-fail') return route.fulfill({ status: 403, body: 'Forbidden' });
			return route.fulfill({ contentType: 'application/x-protobuf', body: tile });
		}
		if (u.pathname.startsWith('/fonts/')) {
			const [, , stack, file] = decodeURIComponent(u.pathname).split('/');
			const font = stack.split(',')[0];
			try {
				return route.fulfill({ contentType: 'application/x-protobuf', body: readFileSync(`${STATIC_MAP}fonts/${font}/${file}`) });
			} catch {
				return route.fulfill({ contentType: 'application/x-protobuf', body: Buffer.alloc(0) });
			}
		}
		if (u.pathname.startsWith('/sprites/')) {
			const file = u.pathname.split('/').pop()!.replace('ofm', 'light');
			const type = file.endsWith('.png') ? 'image/png' : 'application/json';
			return route.fulfill({ contentType: type, body: readFileSync(`${STATIC_MAP}sprites/${file}`) });
		}
		return route.fulfill({ status: 404, body: 'Not found' });
	});
	return record;
}

/** A small style in the OpenMapTiles schema, in place of the Liberty style. */
function ofmStyle() {
	return {
		version: 8,
		name: 'Liberty (test)',
		glyphs: `https://${OFM}/fonts/{fontstack}/{range}.pbf`,
		sprite: `https://${OFM}/sprites/ofm_f384/ofm`,
		sources: {
			openmaptiles: { type: 'vector', tiles: [`https://${OFM}/planet/test/{z}/{x}/{y}.pbf`], minzoom: 0, maxzoom: 0 }
		},
		layers: [
			{ id: 'background', type: 'background', paint: { 'background-color': '#f8f4f0' } },
			{ id: 'water', type: 'fill', source: 'openmaptiles', 'source-layer': 'water', paint: { 'fill-color': '#9fc8f0' } },
			{ id: 'highway', type: 'line', source: 'openmaptiles', 'source-layer': 'transportation', paint: { 'line-color': '#e9ac77', 'line-width': 3 } },
			{
				id: 'place_city',
				type: 'symbol',
				source: 'openmaptiles',
				'source-layer': 'place',
				layout: { 'text-field': ['get', 'name'], 'text-font': ['Noto Sans Regular'], 'text-size': 16 }
			}
		]
	};
}

/** Record CSP violations in the page. */
export async function recordCsp(page: Page) {
	await page.addInitScript(() => {
		const w = window as unknown as { __csp: string[] };
		w.__csp = [];
		document.addEventListener('securitypolicyviolation', (e) => w.__csp.push(`${e.violatedDirective} ${e.blockedURI}`));
	});
}

export async function cspViolations(page: Page): Promise<string[]> {
	return page.evaluate(() => (window as unknown as { __csp: string[] }).__csp ?? []);
}

/** Wait until the map has a style, its sources are loaded and the tiles are drawn. */
export async function waitForMap(page: Page, kind?: string) {
	await page.waitForFunction(
		(k) => {
			const s = (window as unknown as { __scoutMap?: { kind: string | null; map: { loaded(): boolean; areTilesLoaded(): boolean; isStyleLoaded(): boolean } | null } }).__scoutMap;
			if (!s || !s.map || (k && s.kind !== k)) return false;
			return s.map.isStyleLoaded() && s.map.loaded() && s.map.areTilesLoaded();
		},
		kind,
		{ timeout: 30_000 }
	);
}

/** Return the IDs of the rendered features of the given layers. */
export async function rendered(page: Page, layers: string[]): Promise<number> {
	return page.evaluate((ids) => {
		const m = (window as unknown as { __scoutMap: { map: { getLayer(id: string): unknown; queryRenderedFeatures(o: unknown): unknown[] } } }).__scoutMap.map;
		const present = ids.filter((id) => m.getLayer(id));
		return present.length ? m.queryRenderedFeatures({ layers: present }).length : 0;
	}, layers);
}

export async function noHorizontalScroll(page: Page) {
	const [sw, iw] = await page.evaluate(() => [document.documentElement.scrollWidth, window.innerWidth]);
	expect(sw).toBeLessThanOrEqual(iw);
}

/** Each listed host is the app, OpenFreeMap or nothing else (acceptance: network log). */
export function expectOnlyAllowedHosts(record: { hosts: Set<string>; external: string[] }, baseURL: string) {
	const app = new URL(baseURL).host;
	expect(record.external).toEqual([]);
	for (const h of record.hosts) expect([app, OFM]).toContain(h);
}

interface CameraMap {
	getCenter(): { lng: number; lat: number };
	getPadding(): { left: number; right: number; top: number; bottom: number };
}

/** The map center [lng, lat]. With the panel padding, this is the center of the free part of the map. */
export async function mapCenter(page: Page): Promise<[number, number]> {
	return page.evaluate(() => {
		const m = (window as unknown as { __scoutMap: { map: CameraMap } }).__scoutMap.map;
		const c = m.getCenter();
		return [c.lng, c.lat] as [number, number];
	});
}

/** The map padding: the map edges that the floating panels cover. Null before the map exists. */
export async function mapPadding(page: Page): Promise<{ left: number; right: number; top: number; bottom: number } | null> {
	return page.evaluate(() => {
		const m = (window as unknown as { __scoutMap?: { map: CameraMap | null } }).__scoutMap?.map;
		if (!m) return null;
		const p = m.getPadding();
		return { left: Math.round(p.left), right: Math.round(p.right), top: Math.round(p.top), bottom: Math.round(p.bottom) };
	});
}

/** Record one side of the map padding on each frame for ms milliseconds. Start it before the action. */
export function samplePadding(page: Page, side: 'left' | 'right' | 'top' | 'bottom', ms: number): Promise<number[]> {
	return page.evaluate(
		([s, d]) =>
			new Promise<number[]>((done) => {
				const m = (window as unknown as { __scoutMap: { map: CameraMap } }).__scoutMap.map;
				const out: number[] = [];
				const t0 = performance.now();
				const step = () => {
					out.push(m.getPadding()[s as 'left']);
					if (performance.now() - t0 < (d as number)) requestAnimationFrame(step);
					else done(out);
				};
				requestAnimationFrame(step);
			}),
		[side, ms] as const
	);
}

/** Open the Layers popover (owner, 2026-11-18: the Saved Areas and the pills of the layers that are on are in it). */
export async function openLayers(page: Page) {
	const sheet = page.getByTestId('layer-sheet');
	if (!(await sheet.isVisible())) await page.getByTestId('layers-chip').click();
	await expect(sheet).toBeVisible();
}

/** The Saved Areas button, in the open Layers popover. */
export async function areasButton(page: Page): Promise<Locator> {
	await openLayers(page);
	return page.getByTestId('saved-areas');
}

/** The pill of a layer that is on, in the open Layers popover. */
export async function pillOf(page: Page, key: string): Promise<Locator> {
	await openLayers(page);
	return page.locator(`[data-pill="${key}"]`);
}

/** The pills of the layers that are on, in the open Layers popover. */
export async function pillBar(page: Page): Promise<Locator> {
	await openLayers(page);
	return page.getByTestId('pill-bar');
}

/** Close the Layers popover when it is open, so that a later tap lands on the map. */
export async function closeLayers(page: Page) {
	const sheet = page.getByTestId('layer-sheet');
	if (await sheet.isVisible()) await sheet.getByRole('button', { name: 'Close the layer list' }).click();
	await expect(sheet).toHaveCount(0);
}
