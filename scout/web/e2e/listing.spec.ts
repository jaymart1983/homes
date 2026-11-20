// UI-01 browser checks: filters, cluster and stack counts, price labels, local search, listing panel
// (round icon buttons, ratings, proxy gallery with arrows and thumbnails, tap-only portal links, provenance),
// rating emojis on the price pills, Feed > New counts and saved searches.
// CSP test: no page loads a portal URL. The network guard aborts and records each host outside the
// app, OpenFreeMap and the signed photo proxy (answered here with a test image).
import { expect, test, type BrowserContext, type Page } from '@playwright/test';
import { closeLayers, cspViolations, expectOnlyAllowedHosts, guardNetwork, mockApi, noHorizontalScroll, pillOf, recordCsp, waitForMap } from './helpers';

const PROXY = 'https://img.scoutguide.net';
const PORTAL_HOSTS = /redfin\.com|zillow\.com|realtor\.com|homes\.com|trulia\.com|cdn-redfin\.com|rdcpix\.com|zillowstatic\.com/;
const REDFIN_PAGE = 'https://www.redfin.com/UT/Salt-Lake-City/1-Test-St-84101/home/91000001';
const ZILLOW_PAGE = 'https://www.zillow.com/homedetails/55500001_zpid/';
// Z-02: the Zillow subtype of each test listing. Listing 7 has no Zillow row.
const ZILLOW_SUBTYPE: Record<number, string> = { 1: 'fsbo', 4: 'auction', 5: 'new_construction', 6: 'bank_owned' };
const STACK: [number, number] = [-111.85, 40.65];
// A 1x1 PNG for the proxy answers.
const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=', 'base64');

function day(offset: number): string {
	const d = new Date();
	d.setDate(d.getDate() + offset);
	return d.toISOString().slice(0, 10);
}

function listing(id: number, coords: [number, number], props: Record<string, unknown>) {
	return {
		type: 'Feature',
		id,
		geometry: { type: 'Point', coordinates: coords },
		properties: {
			address_line: `${id} Test St`,
			city: 'Salt Lake City',
			state: 'UT',
			postal_code: '84101',
			status: 'active',
			list_price: 450000,
			in_band: true,
			price_known: true,
			is_builder_plan: false,
			listing_kind: 'mls',
			beds: 3,
			baths: 2,
			sqft: 1800,
			list_date: day(-40),
			legacy: false,
			source: 'realtyapi-redfin',
			...props
		}
	};
}

const LISTINGS = {
	type: 'FeatureCollection',
	features: [
		listing(1, [-111.88, 40.76], { list_date: day(-2) }),
		listing(2, [-111.95, 40.7], { list_price: 1500000, in_band: false }),
		listing(3, [-111.9, 40.72], { is_builder_plan: true, listing_kind: 'builder_plan', list_price: 520000 }),
		listing(4, STACK, { address_line: '400 Tower Ave', unit: '101', list_price: 300000 }),
		listing(5, STACK, { address_line: '400 Tower Ave', unit: '202', list_price: 320000 }),
		listing(6, STACK, { address_line: '400 Tower Ave', unit: '303', list_price: 340000 }),
		listing(7, [-111.8, 40.6], { list_price: 700000, beds: 4, sqft: 3000 }),
		listing(8, [-111.83, 40.62], { status: 'pending', list_price: 610000, beds: 5 })
	]
};

const AREAS = [
	{ id: 31, slug: 'ut-test-area', name: 'Test Area', kind: 'city', region: 'utah', parent_id: null, collect: false, label_lat: 40.75, label_lon: -111.88, west: -111.95, south: 40.7, east: -111.85, north: 40.8 },
	{ id: 32, slug: 'ut-salt-lake-county', name: 'Salt Lake County', kind: 'county', region: 'utah', parent_id: null, collect: true, label_lat: 40.66, label_lon: -111.92, west: -112.26, south: 40.41, east: -111.55, north: 40.92 }
];

function detail(id: number, passes: boolean) {
	const f = LISTINGS.features.find((x) => x.id === id)!;
	return {
		id,
		lat: (f.geometry.coordinates as number[])[1],
		lon: (f.geometry.coordinates as number[])[0],
		...f.properties,
		open_house_at: new Date(Date.now() + 3 * 86_400_000).toISOString(),
		detail: { description: 'Bright home with a large yard.', insurance_estimate: 1200, property_tax_rate: 0.55, mls_disclaimer: 'Test MLS.' },
		portal_links: [
			{ scheme: 'redfin', label: 'Redfin', url: REDFIN_PAGE },
			...(id in ZILLOW_SUBTYPE ? [{ scheme: 'zillow', label: 'Zillow', url: ZILLOW_PAGE }] : [])
		],
		zillow_subtype: ZILLOW_SUBTYPE[id] ?? null,
		photos: passes
			? { count: 3, passes_filter: true, reason: null, message: null, proxy_ready: true, cover: { seq: 0, medium: `${PROXY}/r/m/photo/48/a_0.jpg?e=1&s=x`, large: `${PROXY}/r/l/photo/48/a_0.jpg?e=1&s=x` } }
			: { count: 3, passes_filter: false, reason: 'below_min_sqft', message: 'Photos outside your filter', proxy_ready: true, cover: null },
		events: [
			{ at: '2026-10-01T00:00:00Z', kind: 'listed', price: 470000, status: 'active', source: 'realtyapi-redfin' },
			{ at: '2026-10-20T00:00:00Z', kind: 'price_change', price: 450000, status: null, source: 'realtyapi-redfin' }
		]
	};
}

const PROVENANCE = {
	listing: {
		source: 'realtyapi-redfin',
		source_name: 'RealtyAPI Redfin',
		source_kind: 'api',
		trust_rank: 50,
		first_seen_at: '2026-11-14T10:00:00Z',
		last_seen_at: '2026-11-14T12:00:00Z',
		updated_at: '2026-11-14T12:00:00Z',
		created_by: 'connector:realtyapi-redfin',
		updated_by: 'connector:realtyapi-redfin',
		field_source: { list_price: 'realtyapi-redfin' },
		locked_fields: [],
		last_run_id: 5,
		detail_state: 'done',
		miss_count: 0
	},
	external_ids: [{ scheme: 'redfin', external_id: '91000001' }],
	raw_records: [{ id: 9, source: 'realtyapi-redfin', external_id: 'redfin:91000001', first_seen_at: '2026-11-14T10:00:00Z', last_seen_at: '2026-11-14T12:00:00Z', is_current: true, parse_status: 'ok' }],
	last_run: { id: 5, kind: 'pull', started_at: '2026-11-14T12:00:00Z', finished_at: '2026-11-14T12:01:00Z', outcome: 'ok', complete_pull: true },
	detail: { fetched_at: '2026-11-14T12:05:00Z', mls_source_name: 'UtahRealEstate.com' }
};

interface Calls {
	puts: { path: string; body: unknown; csrf: string | null }[];
	posts: { path: string; body: unknown }[];
	paths: string[];
}

/** UI-01 API answers. Playwright checks the last route first, so these answer before mockApi. */
async function mockListingApi(ctx: BrowserContext): Promise<Calls> {
	const calls: Calls = { puts: [], posts: [], paths: [] };
	// Anna rated listing 1 up 4 (😍). AiF rated listing 8 up 2 (😊). Owner (user 1) has no rating yet.
	const marks: Record<string, unknown>[] = [
		{ entity_type: 'listing', entity_id: 1, user_id: 2, user_name: 'Anna', actor: 'user', is_favorite: true, dismissed: false, want_to_go: false, rating: 4, via: 'ui', updated_at: '2026-11-17T10:00:00Z' },
		{ entity_type: 'listing', entity_id: 8, user_id: null, user_name: 'AiF', actor: 'aif', is_favorite: true, dismissed: false, want_to_go: false, rating: 2, via: 'air', updated_at: '2026-11-17T10:00:00Z' }
	];
	const saved: Record<string, unknown>[] = [];
	await ctx.route(/\/api\//, async (route) => {
		const req = route.request();
		const url = new URL(req.url());
		const path = url.pathname;
		const method = req.method();
		calls.paths.push(path + url.search);
		const json = (status: number, body: unknown) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
		if (path === '/api/listings.geojson') return json(200, LISTINGS);
		if (path === '/api/areas') return json(200, { areas: AREAS });
		if (path === '/api/areas/31/listing-ids') return json(200, { area_id: 31, ids: [1, 2, 3] });
		if (path === '/api/marks' && method === 'GET') return json(200, { marks });
		const mark = path.match(/^\/api\/marks\/listing\/(\d+)$/);
		if (mark && method === 'PUT') {
			const body = req.postDataJSON() as Record<string, unknown>;
			calls.puts.push({ path, body, csrf: req.headers()['x-csrf-token'] ?? null });
			const id = Number(mark[1]);
			let row = marks.find((m) => m.entity_id === id && m.user_id === 1) as Record<string, unknown> | undefined;
			if (!row) {
				row = { entity_type: 'listing', entity_id: id, user_id: 1, user_name: 'Owner', actor: 'user', is_favorite: false, dismissed: false, want_to_go: false, rating: null, via: 'ui', updated_at: new Date().toISOString() };
				marks.push(row);
			}
			// The server rule: the rating sets the favorite (up) and "not for us" (down).
			if ('visited' in body) return json(422, { detail: 'Visited is not a listing mark.' });
			row.rating = body.clear_rating ? null : (body.rating as number);
			row.is_favorite = typeof row.rating === 'number' && row.rating > 0;
			row.dismissed = typeof row.rating === 'number' && row.rating < 0;
			return json(200, { mark: { ...row } });
		}
		if (path === '/api/saved-searches' && method === 'GET') return json(200, { saved_searches: saved });
		if (path === '/api/saved-searches' && method === 'POST') {
			const body = req.postDataJSON() as Record<string, unknown>;
			calls.posts.push({ path, body });
			const row = { id: saved.length + 1, user_id: 1, user_name: 'Owner', entity_type: 'listing', created_via: 'ui', created_at: '', updated_at: '', mine: true, ...body };
			saved.push(row);
			return json(201, { saved_search: row });
		}
		if (path === '/api/listings/1') return json(200, detail(1, true));
		if (path === '/api/listings/7') return json(200, detail(7, false));
		if (/^\/api\/listings\/[456]$/.test(path)) return json(200, detail(Number(path.split('/').pop()), true));
		if (path === '/api/listings/1/photos')
			return json(200, {
				listing_id: 1,
				filter: { passes: true, reason: null, message: null },
				proxy_ready: true,
				photos: [0, 1, 2].map((seq) => ({ seq, medium: `${PROXY}/r/m/photo/48/a_${seq}.jpg?e=1&s=x`, large: `${PROXY}/r/l/photo/48/a_${seq}.jpg?e=1&s=x` }))
			});
		if (/^\/api\/listings\/\d+\/provenance$/.test(path)) return json(200, PROVENANCE);
		if (path === '/api/feed/summary')
			return json(200, { area: null, days: 7, counts: { new: 4, active: 120, pending: 9, unknown_status: 3, removed: 2 } });
		if (path === '/api/feed/new')
			return json(200, {
				days: 7,
				saved_searches: [{ saved_search: { id: 1, name: 'Three beds', notify: 'push', mine: true, user_name: 'Owner' }, error: null, matches: [{ id: 1, address_line: '1 Test St', city: 'Salt Lake City', status: 'active', list_price: 450000, beds: 3, baths: 2, sqft: 1800, list_date: day(-2) }] }],
				price_changes: [{ id: 1, address_line: '1 Test St', city: 'Salt Lake City', status: 'active', list_price: 450000, at: '2026-11-13T00:00:00Z', old_price: 470000, new_price: 450000 }],
				favorites: [{ id: 7, address_line: '7 Test St', city: 'Salt Lake City', status: 'active', list_price: 700000, favorite_of: ['Owner'] }]
			});
		return route.fallback();
	});
	// The signed photo proxy: answer with a test image. No request leaves the test computer.
	await ctx.route(`${PROXY}/**`, (route) => route.fulfill({ status: 200, contentType: 'image/png', body: PNG }));
	return calls;
}

async function setup(page: Page, context: BrowserContext, baseURL: string) {
	await recordCsp(page);
	await mockApi(context);
	const net = await guardNetwork(context, baseURL, 'mock');
	const calls = await mockListingApi(context);
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	return { net, calls };
}

async function jump(page: Page, center: [number, number], zoom: number) {
	await page.evaluate(
		([c, z]) => (window as unknown as { __scoutMap: { map: { jumpTo(o: unknown): void } } }).__scoutMap.map.jumpTo({ center: c, zoom: z }),
		[center, zoom] as const
	);
	await waitForMap(page, 'openfreemap');
}

async function clickAt(page: Page, lngLat: [number, number]) {
	const box = await page.getByTestId('map').boundingBox();
	const p = await page.evaluate((c) => (window as unknown as { __scoutMap: { map: { project(c: [number, number]): { x: number; y: number } } } }).__scoutMap.map.project(c), lngLat);
	await page.mouse.click(box!.x + p.x, box!.y + p.y);
}

function layerFeatures(page: Page, layer: string) {
	return page.evaluate((id) => {
		const m = (window as unknown as { __scoutMap: { map: { queryRenderedFeatures(o: unknown): { properties: Record<string, unknown> }[] } } }).__scoutMap.map;
		return m.queryRenderedFeatures({ layers: [id] }).map((f) => f.properties);
	}, layer);
}

test('filters: builder plans and out-of-band rows hidden by default, each filter changes the map', async ({ page, context, baseURL }) => {
	await setup(page, context, baseURL!);
	const chip = (await pillOf(page, 'listings'));
	await expect(chip).toHaveText('Listings (6)');
	// The map shows no hidden-listings note (owner, 2026-11-17). The filter sheet has the choices.
	await expect(page.getByTestId('hidden-note')).toHaveCount(0);
	// The Listings pill opens the listing filters (S5: no separate Filters chip).
	await expect(page.getByTestId('filters-chip')).toHaveCount(0);
	await chip.click();
	const sheet = page.getByTestId('filter-sheet');
	await sheet.getByLabel('Beds').selectOption('4');
	await expect(page.getByTestId('filter-shown')).toHaveText('2 listings');
	await sheet.getByLabel('Price to (USD)').fill('650000');
	await sheet.getByLabel('Price to (USD)').blur();
	await expect(page.getByTestId('filter-shown')).toHaveText('1 listings');
	await sheet.getByLabel('Beds').selectOption('');
	await sheet.getByLabel('Pending').uncheck();
	await expect(page.getByTestId('filter-shown')).toHaveText('4 listings');
	await sheet.getByLabel('Builder plans').check();
	await expect(page.getByTestId('filter-shown')).toHaveText('5 listings');
	await sheet.getByLabel('Listed').selectOption('7');
	await expect(page.getByTestId('filter-shown')).toHaveText('1 listings');
	await sheet.getByLabel('Listed').selectOption('');
	await sheet.getByLabel('Price to (USD)').fill('');
	await sheet.getByLabel('Price to (USD)').blur();
	await sheet.getByLabel('Outside the price band').check();
	await expect(page.getByTestId('filter-shown')).toHaveText('7 listings');
	// Owner, 2026-11-18: no Area choice in the filter. The Saved Areas of the Layers popover replace it.
	await expect(sheet.getByLabel('Test Area')).toHaveCount(0);
	await sheet.getByRole('button', { name: 'Reset' }).click();
	await expect(page.getByTestId('filter-shown')).toHaveText('6 listings');
	await noHorizontalScroll(page);
	await sheet.getByRole('button', { name: 'Done' }).click();
	await expect(sheet).toHaveCount(0);
	await expect((await pillOf(page, 'listings'))).toHaveAttribute('data-changed', '0');
});

test('no clusters: a dot for each listing, a count for each stack, price pills at street zoom', async ({ page, context, baseURL }) => {
	await setup(page, context, baseURL!);
	await jump(page, [-111.86, 40.68], 8);
	// S5: zoomed out, each listing is a small dot with no number and no price.
	expect(await page.evaluate(() => (window as unknown as { __scoutMap: { map: { getLayer(id: string): unknown } } }).__scoutMap.map.getLayer('listings-clusters'))).toBeUndefined();
	await expect.poll(async () => (await layerFeatures(page, 'listings-dots')).length).toBeGreaterThan(1);
	expect((await layerFeatures(page, 'listings-price')).length).toBe(0);
	expect((await layerFeatures(page, 'listings-stack-count')).length).toBe(0);
	// Three listings share one point. They stay one dot with the count 3.
	await jump(page, STACK, 17);
	const stacks = await layerFeatures(page, 'listings-stacks');
	expect(stacks.map((s) => s.stack_n)).toEqual([3]);
	expect((await layerFeatures(page, 'listings-stack-count')).length).toBe(1);
	expect((await layerFeatures(page, 'listings-price')).length).toBe(0);
	await clickAt(page, STACK);
	const list = page.getByTestId('stack-list');
	await expect(list).toContainText('3 listings at this point');
	await list.getByRole('button', { name: /Unit 202/ }).click();
	await expect(page.getByTestId('listing-panel')).toContainText('400 Tower Ave');
	// Street zoom: a price label for a single listing.
	await jump(page, [-111.88, 40.76], 15);
	await expect.poll(async () => (await layerFeatures(page, 'listings-price')).map((p) => p.price_label)).toContain('450K');
	await jump(page, [-111.88, 40.76], 11.4);
	expect((await layerFeatures(page, 'listings-price')).length).toBe(0);
	expect((await layerFeatures(page, 'listings-dots')).length).toBeGreaterThan(0);
});

test('markers: a rating emoji on the price pill, the AiF rating with a sparkle flag, no emoji with no rating', async ({ page, context, baseURL }) => {
	await setup(page, context, baseURL!);
	await jump(page, [-111.83, 40.62], 15);
	await expect.poll(async () => (await layerFeatures(page, 'listings-price')).find((p) => p.id === 8)?.rating_emojis).toBe('😊');
	const pill = (await layerFeatures(page, 'listings-price')).find((p) => p.id === 8)!.pill as string;
	expect(pill).toBe('lp|r|fa|😊|610K');
	expect(await page.evaluate((id) => (window as unknown as { __scoutMap: { map: { hasImage(id: string): boolean } } }).__scoutMap.map.hasImage(id), pill)).toBe(true);
	await jump(page, [-111.8, 40.6], 15);
	await expect.poll(async () => (await layerFeatures(page, 'listings-price')).find((p) => p.id === 7)?.pill).toBe('lp|r|||700K');
	// The rating filter: rated up by AiF keeps listing 8 only.
	await (await pillOf(page, 'listings')).click();
	const sheet = page.getByTestId('filter-sheet');
	await sheet.getByTestId('rating-filter').getByLabel('AiF').check();
	await expect(page.getByTestId('filter-shown')).toHaveText('1 listings');
	await sheet.getByTestId('rating-filter').getByLabel('Thumb down').check();
	await expect(page.getByTestId('filter-shown')).toHaveText('0 listings');
});

test('map search over local data: a listing address and an area name', async ({ page, context, baseURL }) => {
	const { calls } = await setup(page, context, baseURL!);
	const box = page.getByRole('combobox', { name: 'Search the map and Files' });
	const before = calls.paths.length;
	await box.fill('400 tower');
	const results = page.getByTestId('search-results');
	await expect(results.getByRole('option')).toHaveCount(3);
	// A keystroke sends no request.
	expect(calls.paths.length).toBe(before);
	await box.fill('7 test');
	await results.getByRole('button', { name: /7 Test St/ }).click();
	await expect(page.getByTestId('listing-panel')).toContainText('$700,000');
	await box.fill('test ar');
	await results.getByRole('button', { name: /Test Area/ }).click();
	await expect
		.poll(() =>
			page.evaluate(() => {
				const c = (window as unknown as { __scoutMap: { map: { getCenter(): { lng: number; lat: number } } } }).__scoutMap.map.getCenter();
				return c.lng > -111.95 && c.lng < -111.85 && c.lat > 40.7 && c.lat < 40.8;
			})
		)
		.toBe(true);
	await box.fill('zzzz');
	await expect(results).toContainText('No match');
});

test('listing panel: round icon buttons, ratings, photo arrows and thumbnails, tap-only portal links, provenance, no portal request', async ({ page, context, baseURL }) => {
	const { net, calls } = await setup(page, context, baseURL!);
	await jump(page, [-111.88, 40.76], 15);
	await clickAt(page, [-111.88, 40.76]);
	const panel = page.getByTestId('listing-panel');
	await expect(panel).toContainText('$450,000');
	await expect(panel.getByTestId('open-houses').locator('li')).toHaveCount(1);
	await expect(panel.getByTestId('history')).toContainText('Price change $450,000');

	// Round icon buttons across the top. Each one has its full name as tooltip and aria-label.
	const actions = panel.getByTestId('listing-actions');
	const named = await actions.locator('button, a').evaluateAll((els) => els.map((e) => [e.getAttribute('aria-label'), e.getAttribute('title')]));
	expect(named.map((n) => n[0])).toEqual(['Thumb up', 'Thumb down', 'Get area report', 'Research', 'Add to Files', 'Open in Redfin', 'Open in Zillow', 'Open in Google Maps']);
	for (const [label, title] of named) expect(title).toBe(label);
	expect(await actions.locator('svg').count()).toBe(8);
	// No Favorite, Not for us, Visited or star buttons any more.
	await expect(panel.getByRole('button', { name: /Favorite|Not for us|Visited|of 5/ })).toHaveCount(0);
	// The ratings of the other person and of AiR or AiF show as one short line.
	await expect(actions.getByTestId('rated-by')).toHaveText('Anna 😍');

	// Ratings: thumb up opens the scale of 5 emojis. The change request has the CSRF header.
	await actions.getByRole('button', { name: 'Thumb up' }).click();
	const scale = actions.getByTestId('rating-scale');
	await expect(scale.getByRole('button')).toHaveText(['🙂', '😊', '😄', '😍', '🤩']);
	await scale.getByRole('button', { name: 'Love it' }).click();
	await expect(scale).toHaveCount(0);
	const up = actions.getByTestId('rate-up');
	await expect(up).toHaveAttribute('aria-pressed', 'true');
	await expect(up).toHaveText('😍');
	await expect(up).toHaveAttribute('title', 'Thumb up: Love it 😍');
	// A tap on the emoji of the current rating clears it.
	await up.click();
	await scale.getByRole('button', { name: 'Love it (tap to clear)' }).click();
	await expect(up).toHaveAttribute('aria-pressed', 'false');
	await up.click();
	await scale.getByRole('button', { name: 'Must see' }).click();
	// The price pill shows both persons: Owner first, then Anna.
	await expect.poll(async () => (await layerFeatures(page, 'listings-price')).find((p) => p.id === 1)?.rating_emojis).toBe('🤩😍');
	await expect.poll(async () => (await layerFeatures(page, 'listings-price')).find((p) => p.id === 1)?.fav).toBe(true);
	// Thumb down hides the listing, like "not for us" before.
	await actions.getByRole('button', { name: 'Thumb down' }).click();
	await scale.getByRole('button', { name: 'Dislike', exact: true }).click();
	await expect(actions.getByTestId('rate-down')).toHaveText('🙁');
	await expect((await pillOf(page, 'listings'))).toHaveText('Listings (5)');
	await closeLayers(page);
	expect(calls.puts.map((p) => p.body)).toEqual([{ rating: 4 }, { clear_rating: true }, { rating: 5 }, { rating: -3 }]);
	expect(calls.puts.every((p) => p.csrf !== null)).toBe(true);

	// Gallery: a grid of all photos. Each photo comes from the signed proxy only (e2e/photo-overlay.spec.ts has the rest).
	const gallery = panel.getByTestId('gallery');
	const tiles = gallery.getByTestId('gallery-tile');
	await expect(tiles).toHaveCount(3);
	// The first tile has the rating badge of the map pill: the persons first, and a tooltip with each rater.
	const badge = tiles.first().getByTestId('rating-badge');
	await expect(badge).toContainText('😍');
	await expect(badge).toHaveAttribute('title', /Anna: 😍 love it/);
	await expect(tiles.locator('img')).toHaveCount(3);
	for (const src of await tiles.locator('img').evaluateAll((els) => els.map((e) => e.getAttribute('src') ?? ''))) {
		expect(src.startsWith(`${PROXY}/r/m/photo/`)).toBe(true);
	}
	await expect(tiles.first().locator('img')).toHaveAttribute('referrerpolicy', 'no-referrer');
	await expect(tiles.nth(1)).toHaveAttribute('href', '/listing/1/photos?i=1');
	// A tile opens the overlay lightbox. Escape shows the overlay grid. A second Escape closes the overlay.
	await tiles.nth(0).click();
	const overlay = page.getByTestId('photo-overlay');
	await expect(overlay.getByTestId('photo-lightbox')).toBeVisible();
	await page.keyboard.press('Escape');
	await expect(overlay.getByTestId('photo-lightbox')).toHaveCount(0);
	const thumbs = overlay.getByTestId('overlay-thumbs');
	await expect(thumbs.locator('img')).toHaveCount(3);
	for (const src of await thumbs.locator('img').evaluateAll((els) => els.map((e) => e.getAttribute('src') ?? ''))) {
		expect(src.startsWith(`${PROXY}/r/`)).toBe(true);
	}
	await page.keyboard.press('Escape');
	await expect(overlay).toHaveCount(0);

	// Portal links: round icon links that open only on a tap. The icons are vendored SVG paths.
	const links = actions.getByTestId('outside-link');
	await expect(links).toHaveCount(3);
	await expect(links.nth(0)).toHaveAttribute('href', REDFIN_PAGE);
	// Z-02: the Zillow link has the zpid form. The panel builds no search link from the address.
	await expect(links.nth(1)).toHaveAttribute('href', ZILLOW_PAGE);
	await expect(panel.getByTestId('subtype-badge')).toHaveText('FSBO');
	for (const a of await links.all()) {
		await expect(a).toHaveAttribute('target', '_blank');
		await expect(a).toHaveAttribute('rel', 'noopener noreferrer');
		await expect(a).toHaveAttribute('referrerpolicy', 'no-referrer');
		// No prefetch and no preview: SvelteKit must not preload the link, and the link has no ping.
		await expect(a).toHaveAttribute('data-sveltekit-preload-data', 'off');
		await expect(a).toHaveAttribute('data-sveltekit-preload-code', 'off');
		expect(await a.getAttribute('ping')).toBeNull();
	}
	// Hover on a portal link: no prefetch and no preload.
	await links.nth(0).hover();
	await links.nth(1).hover();
	await page.waitForTimeout(300);

	// Provenance drawer.
	await panel.getByText('Where did this come from?').click();
	await expect(panel.getByTestId('provenance')).toContainText('redfin: 91000001');
	await expect(panel.getByTestId('provenance')).toContainText('UtahRealEstate.com');

	// CSP test: no page element and no request names a portal host, except the tap-only links.
	const portalRefs = await page.evaluate((rx) => {
		const re = new RegExp(rx);
		return [...document.querySelectorAll('img, link, script, iframe, source, video, audio, object, embed')]
			.map((el) => el.getAttribute('src') ?? el.getAttribute('href') ?? el.getAttribute('data') ?? '')
			.filter((v) => re.test(v));
	}, PORTAL_HOSTS.source);
	expect(portalRefs).toEqual([]);
	expect(net.external.filter((u) => PORTAL_HOSTS.test(u))).toEqual([]);
	expect([...net.hosts].filter((h) => PORTAL_HOSTS.test(h))).toEqual([]);
	expect(await cspViolations(page)).toEqual([]);
	expectOnlyAllowedHosts({ hosts: new Set([...net.hosts].filter((h) => h !== 'img.scoutguide.net')), external: net.external }, baseURL!);
	await noHorizontalScroll(page);
});

test('a listing outside the photo filter shows no photo and loads no photo URL', async ({ page, context, baseURL }) => {
	const { calls } = await setup(page, context, baseURL!);
	await jump(page, [-111.8, 40.6], 15);
	await clickAt(page, [-111.8, 40.6]);
	const panel = page.getByTestId('listing-panel');
	await expect(panel).toContainText('$700,000');
	await expect(panel.getByTestId('photo-filter-note')).toContainText('Photos outside your filter');
	expect(await panel.locator('img').count()).toBe(0);
	expect(calls.paths.some((p) => p.startsWith('/api/listings/7/photos'))).toBe(false);
	// Z-02: a listing with no stored zpid has no Zillow button and no badge.
	await expect(panel.getByTestId('outside-link')).toHaveCount(2);
	expect(await panel.getByTestId('outside-link').evaluateAll((els) => els.map((e) => e.getAttribute('aria-label')))).toEqual(['Open in Redfin', 'Open in Google Maps']);
	await expect(panel.getByTestId('subtype-badge')).toHaveCount(0);
});

test('Z-02: the panel shows an FSBO, auction or new construction badge from the Zillow subtype', async ({ page, context, baseURL }) => {
	await recordCsp(page);
	await mockApi(context);
	const net = await guardNetwork(context, baseURL!, 'mock');
	await mockListingApi(context);
	const panel = page.getByTestId('listing-panel');
	for (const [id, badge] of [[4, 'Auction'], [5, 'New construction'], [1, 'FSBO']] as const) {
		await page.goto(`/?listing=${id}`);
		await expect(panel.getByTestId('outside-link').nth(1)).toHaveAttribute('href', ZILLOW_PAGE);
		await expect(panel.getByTestId('subtype-badge')).toHaveText(badge);
	}
	// A bank owned home has a Zillow button but no badge.
	await page.goto('/?listing=6');
	await expect(panel.getByTestId('outside-link').nth(2)).toHaveAttribute('aria-label', 'Open in Google Maps');
	expect(await panel.getByTestId('outside-link').evaluateAll((els) => els.map((e) => e.getAttribute('aria-label')))).toEqual(['Open in Redfin', 'Open in Zillow', 'Open in Google Maps']);
	await expect(panel.getByTestId('subtype-badge')).toHaveCount(0);
	expect([...net.hosts].filter((h) => PORTAL_HOSTS.test(h))).toEqual([]);
	expect(net.external.filter((u) => PORTAL_HOSTS.test(u))).toEqual([]);
	expect(await cspViolations(page)).toEqual([]);
	await noHorizontalScroll(page);
});

test('a link /?listing=<id> opens the listing', async ({ page, context, baseURL }) => {
	await recordCsp(page);
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await mockListingApi(context);
	await page.goto('/?listing=7');
	await expect(page.getByTestId('listing-panel')).toContainText('$700,000');
});

test('saved search: save the filters with the notify choice push', async ({ page, context, baseURL }) => {
	const { calls } = await setup(page, context, baseURL!);
	await (await pillOf(page, 'listings')).click();
	const sheet = page.getByTestId('filter-sheet');
	await sheet.getByLabel('Beds').selectOption('3');
	await sheet.getByLabel('Name').fill('Three beds');
	await sheet.getByLabel('New matches').selectOption('push');
	await sheet.getByRole('button', { name: 'Save search' }).click();
	await expect(sheet.getByRole('status')).toContainText('Saved search "Three beds" created.');
	await expect(sheet.getByTestId('saved-searches')).toContainText('Three beds');
	expect(calls.posts).toHaveLength(1);
	const body = calls.posts[0].body as { name: string; notify: string; filters: Record<string, unknown> };
	expect(body.name).toBe('Three beds');
	expect(body.notify).toBe('push');
	expect(body.filters.beds_min).toBe(3);
	expect(body.filters.include_builder_plans).toBe(false);
	expect(body.filters.include_out_of_band).toBe(false);
});

test('Feed > New shows the new, active and removed counts and the lists', async ({ page, context, baseURL }) => {
	await recordCsp(page);
	await mockApi(context);
	const net = await guardNetwork(context, baseURL!, 'mock');
	const calls = await mockListingApi(context);
	await page.goto('/feed');
	await expect(page.getByTestId('count-new')).toHaveText('4');
	await expect(page.getByTestId('count-active')).toHaveText('120');
	await expect(page.getByTestId('count-removed')).toHaveText('2');
	await page.getByLabel('Area').selectOption({ label: 'Test Area (Utah)' });
	await expect.poll(() => calls.paths.some((p) => p.startsWith('/api/feed/summary') && p.includes('area_id=31'))).toBe(true);
	await expect(page.getByTestId('price-changes')).toContainText('$470,000 → $450,000');
	await expect(page.getByTestId('favorites')).toContainText('7 Test St');
	await expect(page.getByText('Three beds')).toBeVisible();
	await noHorizontalScroll(page);
	expect(await page.locator('img').count()).toBe(0);
	expect(await cspViolations(page)).toEqual([]);
	expectOnlyAllowedHosts(net, baseURL!);
	await page.getByTestId('favorites').getByRole('button', { name: /7 Test St/ }).click();
	await expect(page).toHaveURL(/\/\?listing=7$/);
	await expect(page.getByTestId('listing-panel')).toContainText('$700,000');
});

test('photos: a tile opens the lightbox, and Open in new tab of the overlay opens the photo roll', async ({ page, context, baseURL }) => {
	await recordCsp(page);
	await mockApi(context);
	const net = await guardNetwork(context, baseURL!, 'mock');
	await mockListingApi(context);
	await page.goto('/?listing=1');
	const gallery = page.getByTestId('listing-panel').getByTestId('gallery');
	const links = gallery.getByTestId('gallery-tile');
	await expect(links.nth(1)).toHaveAttribute('href', '/listing/1/photos?i=1');
	await expect(links.nth(1)).toHaveAttribute('target', '_blank');
	await expect(links.nth(1)).toHaveAttribute('rel', 'noopener noreferrer');

	// A tap on the second photo opens the overlay lightbox at index 1. Escape shows the overlay grid.
	// Its "Open in new tab" opens the photo roll page. A modifier click on a tile also opens the roll.
	await links.nth(1).click();
	await expect(page.getByTestId('photo-lightbox')).toBeVisible();
	await page.keyboard.press('Escape');
	await expect(page.getByTestId('photo-lightbox')).toHaveCount(0);
	const newTab = page.getByTestId('photo-overlay').getByTestId('overlay-newtab');
	await expect(newTab).toHaveAttribute('href', '/listing/1/photos?i=1');
	const [roll] = await Promise.all([context.waitForEvent('page'), newTab.click()]);
	await expect(roll).toHaveURL(/\/listing\/1\/photos\?i=1$/);
	await expect(roll).toHaveTitle(/1 Test St, Salt Lake City, UT 84101/);
	const photo = roll.getByTestId('roll-photo');
	await expect(photo).toHaveAttribute('src', `${PROXY}/r/l/photo/48/a_1.jpg?e=1&s=x`);
	await expect(photo).toHaveAttribute('referrerpolicy', 'no-referrer');
	await expect(roll.getByTestId('roll-address')).toHaveText('1 Test St, Salt Lake City, UT 84101');
	await expect(roll.getByTestId('roll-thumbs').locator('button[aria-current="true"]')).toHaveAttribute('data-i', '1');

	// The arrow keys and the arrow buttons move the roll. The roll wraps at the two ends.
	await roll.keyboard.press('ArrowRight');
	await expect(photo).toHaveAttribute('src', `${PROXY}/r/l/photo/48/a_2.jpg?e=1&s=x`);
	await expect(roll).toHaveURL(/\?i=2$/);
	await roll.getByRole('button', { name: 'Next photo' }).click();
	await expect(photo).toHaveAttribute('src', `${PROXY}/r/l/photo/48/a_0.jpg?e=1&s=x`);
	await roll.keyboard.press('ArrowLeft');
	await expect(roll.getByTestId('roll-pos')).toHaveText('3 / 3');
	await roll.getByTestId('roll-thumbs').getByRole('button', { name: 'Photo 2' }).click();
	await expect(roll).toHaveURL(/\?i=1$/);

	// A reload shows the same photo.
	await roll.reload();
	await expect(roll.getByTestId('roll-photo')).toHaveAttribute('src', `${PROXY}/r/l/photo/48/a_1.jpg?e=1&s=x`);
	expect([...net.hosts].filter((h) => PORTAL_HOSTS.test(h))).toEqual([]);
	await noHorizontalScroll(roll);
});

test('home type filter: each type checkbox changes the map, no type passes only with Other, Select all resets', async ({ page, context, baseURL }) => {
	await recordCsp(page);
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await mockListingApi(context);
	// Listings 4 to 6 are condos, 7 is land, 8 has no type. The rest are houses.
	const TYPE: Record<number, string | null> = { 4: 'condo', 5: 'condo', 6: 'condo', 7: 'land', 8: null };
	const typed = { ...LISTINGS, features: LISTINGS.features.map((f) => ({ ...f, properties: { ...f.properties, property_type: f.id in TYPE ? TYPE[f.id] : 'single_family' } })) };
	await context.route(/\/api\/listings\.geojson/, (route) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(typed) }));
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	const pill = await pillOf(page, 'listings');
	await pill.click();
	const types = page.getByTestId('type-filter');
	const shownCount = page.getByTestId('filter-shown');
	await expect(shownCount).toHaveText('6 listings');
	await expect(types.getByRole('button', { name: 'Deselect all' })).toBeVisible();
	await types.getByLabel('Condos').uncheck();
	await expect(shownCount).toHaveText('3 listings');
	await types.getByLabel('Other').uncheck();
	await expect(shownCount).toHaveText('2 listings');
	// None checked: no type filter.
	await types.getByRole('button', { name: 'Select all' }).click();
	await types.getByRole('button', { name: 'Deselect all' }).click();
	await expect(types.getByRole('checkbox', { checked: true })).toHaveCount(0);
	await expect(shownCount).toHaveText('6 listings');
	await types.getByLabel('Lots/Land').check();
	await expect(shownCount).toHaveText('1 listings');
	await types.getByRole('button', { name: 'Select all' }).click();
	await expect(shownCount).toHaveText('6 listings');
	// The type filter counts as one changed filter when some types are off.
	await types.getByLabel('Condos').uncheck();
	await page.getByTestId('filter-sheet').getByRole('button', { name: 'Done' }).click();
	await expect(await pillOf(page, 'listings')).toHaveAttribute('data-changed', '1');
});

test.describe('open house filter', () => {
	// The weekend is a local time window. Mountain time and a fixed Thursday noon make it stable.
	test.use({ timezoneId: 'America/Denver' });

	test('open house filter: This weekend and Next 7 days keep the listings with an open house in the window', async ({ page, context, baseURL }) => {
		await recordCsp(page);
		await mockApi(context);
		await guardNetwork(context, baseURL!, 'mock');
		await mockListingApi(context);
		await page.clock.setFixedTime(new Date('2026-11-19T12:00:00-07:00'));
		// 1: Saturday. 4: Friday and Sunday. 7: Tuesday (open_house_at only). 8: a past open house.
		const OPEN: Record<number, Record<string, unknown>> = {
			1: { open_houses: ['2026-11-21T13:00:00-07:00'] },
			4: { open_houses: ['2026-11-20T17:00:00-07:00', '2026-11-22T12:00:00-07:00'] },
			7: { open_houses: null, open_house_at: '2026-11-24T10:00:00-07:00' },
			8: { open_houses: ['2026-11-18T10:00:00-07:00'] }
		};
		const opens = { ...LISTINGS, features: LISTINGS.features.map((f) => ({ ...f, properties: { ...f.properties, ...(OPEN[f.id] ?? {}) } })) };
		await context.route(/\/api\/listings\.geojson/, (route) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(opens) }));
		await page.goto('/');
		await waitForMap(page, 'openfreemap');
		await (await pillOf(page, 'listings')).click();
		const shownCount = page.getByTestId('filter-shown');
		const select = page.getByLabel('Open house');
		await expect(shownCount).toHaveText('6 listings');
		await expect(select).toHaveValue('any');
		await select.selectOption({ label: 'This weekend' });
		await expect(shownCount).toHaveText('2 listings');
		await select.selectOption({ label: 'Next 7 days' });
		await expect(shownCount).toHaveText('3 listings');
		await noHorizontalScroll(page);
		// The open house filter counts as one changed filter when it is not Any.
		await page.getByTestId('filter-sheet').getByRole('button', { name: 'Done' }).click();
		await expect(await pillOf(page, 'listings')).toHaveAttribute('data-changed', '1');
	});
});
