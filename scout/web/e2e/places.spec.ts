// UI-02 checks: layer chips by group, the place card (status with its reason, "Mark closed" and "Mark open",
// Google Maps link), the campground card, and the event layer with a date filter and one pin for a series.
// The tests answer each API request. No test sends a request to a host outside the test server.
import { expect, test, type BrowserContext, type Page, type Route } from '@playwright/test';
import { closeLayers, expectOnlyAllowedHosts, guardNetwork, mockApi, noHorizontalScroll, openLayers, pillOf, recordCsp, rendered, waitForMap } from './helpers';

const PLACE_POINT: [number, number] = [-111.8905, 40.7605];
const EVENT_POINT: [number, number] = [-111.901, 40.768];
// A second venue, about 220 m north. The two pins do not touch at zoom 15.
const EVENT_POINT_2: [number, number] = [-111.901, 40.77];

const CATEGORIES = {
	categories: [
		{ key: 'restaurant', label: 'Restaurant', layer_group: 'daily_life', icon: 'restaurant', sort: 10, count: 2, open_count: 1, closed_count: 1 },
		{ key: 'coffee', label: 'Coffee shop', layer_group: 'daily_life', icon: 'coffee', sort: 20, count: 0, open_count: 0, closed_count: 0 },
		{ key: 'park', label: 'Park', layer_group: 'outdoors', icon: 'park', sort: 90, count: 1, open_count: 0, closed_count: 0 },
		{ key: 'campground', label: 'Campground', layer_group: 'outdoors', icon: 'campground', sort: 100, count: 1, open_count: 1, closed_count: 0 },
		{ key: 'venue', label: 'Event venue', layer_group: 'events', icon: 'venue', sort: 110, count: 1, open_count: 0, closed_count: 0 }
	]
};

const RESTAURANTS = {
	type: 'FeatureCollection',
	features: [
		{
			type: 'Feature',
			id: 501,
			geometry: { type: 'Point', coordinates: PLACE_POINT },
			properties: {
				name: 'Current Fish & Oyster',
				category: 'restaurant',
				status: 'closed',
				address_line: '279 E 300 S',
				city: 'Salt Lake City',
				state: 'UT',
				phone: '801-555-0100',
				website: 'https://example.org/current',
				source: 'overture',
				legacy: false,
				attribution: ['© OpenStreetMap contributors']
			}
		},
		{
			type: 'Feature',
			id: 502,
			geometry: { type: 'Point', coordinates: [-111.8705, 40.7405] },
			properties: { name: 'Open Diner', category: 'restaurant', status: 'open', city: 'Salt Lake City', state: 'UT', source: 'overture', attribution: [] }
		}
	]
};

function statusPayload(person: null | { status: 'open' | 'closed' }) {
	return {
		place_id: 501,
		status: person ? person.status : 'closed',
		reason: person ? 'person' : 'osm_closed',
		reason_text: '',
		votes: {
			person: person ? { status: person.status, by: 'user:1', by_name: 'Owner', by_me: true, at: '2026-11-15T15:00:00+00:00' } : null,
			osm: { status: 'closed', at: '2025-11-21' },
			foursquare: null,
			overture: { status: 'open', source: 'Overture-signals', at: '2026-10-13' }
		}
	};
}

function eventFeature(id: number, title: string, startsAt: string, count: number, coords: [number, number]) {
	return {
		type: 'Feature',
		id,
		geometry: { type: 'Point', coordinates: coords },
		properties: { id, title, category: 'music', starts_at: startsAt, ends_at: null, all_day: false, tz: 'America/Denver', venue: 'Test Hall', status: 'scheduled', review_state: 'accepted', source: 'ticketmaster', series: `s${id}`, count, first_at: startsAt, last_at: startsAt }
	};
}

const EVENT_DETAIL = {
	id: 701,
	title: 'Hamilton',
	category: 'theatre',
	starts_at: '2026-11-21T02:30:00Z',
	ends_at: null,
	all_day: false,
	tz: 'America/Denver',
	status: 'scheduled',
	review_state: 'accepted',
	url: 'https://example.org/hamilton',
	ticket_urls: ['https://tickets.example.org/hamilton'],
	description: 'A musical.',
	venue: 'Test Hall',
	venue_place_id: 9,
	venue_address: '1 Main St',
	venue_city: 'Salt Lake City',
	venue_state: 'UT',
	lat: EVENT_POINT[1],
	lon: EVENT_POINT[0],
	source: 'ticketmaster',
	attribution: 'Event data from Ticketmaster',
	occurrences: [
		{ id: 701, starts_at: '2026-11-21T02:30:00Z', ends_at: null, status: 'scheduled' },
		{ id: 702, starts_at: '2026-11-22T02:30:00Z', ends_at: null, status: 'scheduled' },
		{ id: 703, starts_at: '2026-11-23T02:30:00Z', ends_at: null, status: 'cancelled' }
	]
};

const EVENT_DETAIL_2 = {
	...EVENT_DETAIL,
	id: 710,
	title: 'Farmers Market',
	category: 'market',
	starts_at: '2026-11-28T16:00:00Z',
	venue: 'Market Square',
	lat: EVENT_POINT_2[1],
	lon: EVENT_POINT_2[0],
	occurrences: [{ id: 710, starts_at: '2026-11-28T16:00:00Z', ends_at: null, status: 'scheduled' }]
};

interface Rec {
	eventQueries: { from: string | null; to: string | null }[];
	votes: { body: unknown; csrf: string | null }[];
	placeQueries: string[];
}

/** Answer the UI-02 routes. Each other /api/ path goes to mockApi (helpers.ts). */
async function mockLayers(ctx: BrowserContext): Promise<Rec> {
	const rec: Rec = { eventQueries: [], votes: [], placeQueries: [] };
	let person: null | { status: 'open' | 'closed' } = null;
	await ctx.route(/\/api\/(place-categories|places|events)/, async (route: Route) => {
		const url = new URL(route.request().url());
		const path = url.pathname;
		const json = (status: number, body: unknown) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
		if (path === '/api/place-categories') return json(200, CATEGORIES);
		if (path === '/api/places.geojson') {
			const cat = url.searchParams.get('category') ?? '';
			rec.placeQueries.push(cat);
			if (cat === 'restaurant') return json(200, RESTAURANTS);
			return route.fallback();
		}
		if (path === '/api/places/501/status') {
			if (route.request().method() === 'POST') {
				const body = route.request().postDataJSON();
				rec.votes.push({ body, csrf: route.request().headers()['x-csrf-token'] ?? null });
				person = body.status ? { status: body.status } : null;
				return json(200, { ...statusPayload(person), changed: true, change_set_id: 1 });
			}
			return json(200, statusPayload(person));
		}
		if (path === '/api/places/10/status') {
			return json(200, { place_id: 10, status: 'open', reason: 'osm_open', reason_text: '', votes: { person: null, osm: { status: 'open', at: '2026-01-02' }, foursquare: null, overture: null } });
		}
		if (path === '/api/events.geojson') {
			const from = url.searchParams.get('from');
			const to = url.searchParams.get('to');
			rec.eventQueries.push({ from, to });
			const features =
				from === to
					? [eventFeature(701, 'Hamilton', '2026-11-21T02:30:00Z', 1, EVENT_POINT)]
					: [eventFeature(701, 'Hamilton', '2026-11-21T02:30:00Z', 3, EVENT_POINT), eventFeature(705, 'Jazz Night', '2026-11-22T03:00:00Z', 1, EVENT_POINT), eventFeature(710, 'Farmers Market', '2026-11-28T16:00:00Z', 1, EVENT_POINT_2)];
			return json(200, { type: 'FeatureCollection', features });
		}
		if (path === '/api/events/701') return json(200, EVENT_DETAIL);
		if (path === '/api/events/710') return json(200, EVENT_DETAIL_2);
		return route.fallback();
	});
	return rec;
}

type MapHandle = {
	__scoutMap: { map: { jumpTo(o: unknown): void; panBy(o: [number, number], a: unknown): void; project(c: [number, number]): { x: number; y: number } } };
};

/** Tap the map at a coordinate. A zoom of null keeps the camera, so an open card stays in its place. */
async function tapAt(page: Page, at: [number, number], zoom: number | null) {
	if (zoom !== null) {
		await page.evaluate(
			([c, z]) => (window as unknown as MapHandle).__scoutMap.map.jumpTo({ center: c, zoom: z }),
			[at, zoom] as const
		);
		await waitForMap(page, 'openfreemap');
	}
	const box = await page.getByTestId('map').boundingBox();
	const project = () => page.evaluate((c) => (window as unknown as MapHandle).__scoutMap.map.project(c), at);
	let p = await project();
	// On a phone an open card can cover the point. Then move the map so that the point is in the top third.
	const covered = await page.evaluate(([x, y]) => document.elementFromPoint(x, y)?.tagName !== 'CANVAS', [box!.x + p.x, box!.y + p.y] as const);
	if (covered) {
		await page.evaluate((dy) => (window as unknown as MapHandle).__scoutMap.map.panBy([0, dy], { animate: false }), p.y - box!.height / 3);
		await waitForMap(page, 'openfreemap');
		p = await project();
	}
	await page.mouse.click(box!.x + p.x, box!.y + p.y);
}

/** S5: the Listings pill opens the listing filters. "Hide layer" turns the layer off. */
async function hideListings(page: Page) {
	await (await pillOf(page, 'listings')).click();
	await page.getByTestId('filter-sheet').getByTestId('hide-layer').click();
	await expect((await pillOf(page, 'listings'))).toHaveCount(0);
	await closeLayers(page);
}

test.beforeEach(async ({ page }) => {
	await recordCsp(page);
	await page.addInitScript(() => {
		try {
			localStorage.removeItem('scout.placeLayers');
		} catch {
			// The test then starts with the stored choice.
		}
	});
});

test('layer chips by group: Homes, Daily life, Events, Outdoors, Reference', async ({ page, context, baseURL }) => {
	await mockApi(context);
	const net = await guardNetwork(context, baseURL!, 'mock');
	const rec = await mockLayers(context);
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	await openLayers(page);
	const sheet = page.getByTestId('layer-sheet');
	await expect(sheet.locator('h3')).toHaveText(['Homes', 'Daily life', 'Events', 'Outdoors', 'Reference']);
	await expect(sheet.locator('[data-group="daily_life"] [data-layer="cat:restaurant"]')).toHaveText(/Restaurants \(2\)/);
	// A category with no place has a disabled chip. The campground and venue categories have no place chip.
	await expect(sheet.locator('[data-layer="cat:coffee"]')).toBeDisabled();
	await expect(sheet.locator('[data-layer="cat:campground"]')).toHaveCount(0);
	await expect(sheet.locator('[data-layer="cat:venue"]')).toHaveCount(0);
	await expect(sheet.locator('[data-group="outdoors"] [data-layer="campgrounds"]')).toHaveAttribute('aria-pressed', 'true');
	await expect(sheet.locator('[data-group="outdoors"] [data-layer="cat:park"]')).toBeVisible();
	// No place category loads before its chip is on.
	expect(rec.placeQueries).toEqual(['campground']);
	await sheet.locator('[data-layer="cat:restaurant"]').click();
	await expect(sheet.locator('[data-layer="cat:restaurant"]')).toHaveAttribute('aria-pressed', 'true');
	await expect.poll(() => rendered(page, ['places-points', 'places-clusters'])).toBeGreaterThan(0);
	// S5: each layer that is on has a pill.
	await expect((await pillOf(page, 'cat:restaurant'))).toHaveText('Restaurants (2)');
	// The campground chip of the Outdoors group hides the campground layer and its pill.
	await sheet.locator('[data-layer="campgrounds"]').click();
	await expect.poll(() => rendered(page, ['campgrounds-points'])).toBe(0);
	await expect((await pillOf(page, 'campgrounds'))).toHaveCount(0);
	// The restaurant pill opens its filter. "Hide closed places" removes the closed restaurant from the layer.
	await (await pillOf(page, 'cat:restaurant')).click();
	await expect(sheet).toHaveCount(0);
	const pop = page.getByTestId('layer-popover');
	await expect(pop).toHaveAttribute('data-layer', 'cat:restaurant');
	await pop.getByLabel('Hide closed places').check();
	await expect
		.poll(() =>
			page.evaluate(() => {
				const m = (window as unknown as { __scoutMap: { map: { querySourceFeatures(s: string): { id?: number }[] } } }).__scoutMap.map;
				return m.querySourceFeatures('places').map((f) => f.id);
			})
		)
		.not.toContain(501);
	await expect(pop).toContainText('Restaurants (1)');
	// "Hide layer" in the popover turns the layer off.
	await pop.getByTestId('hide-layer').click();
	await expect((await pillOf(page, 'cat:restaurant'))).toHaveCount(0);
	await expect.poll(() => rendered(page, ['places-points', 'places-clusters'])).toBe(0);
	await noHorizontalScroll(page);
	expectOnlyAllowedHosts(net, baseURL!);
});

test('place card: status with its reason, Mark open and Mark closed, Google Maps link', async ({ page, context, baseURL }) => {
	await mockApi(context);
	const net = await guardNetwork(context, baseURL!, 'mock');
	const rec = await mockLayers(context);
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	await openLayers(page);
	await page.locator('[data-layer="cat:restaurant"]').click();
	await page.getByTestId('layer-sheet').getByRole('button', { name: 'Close the layer list' }).click();
	// Hide the listing layer, so that no listing takes the tap.
	await hideListings(page);
	await tapAt(page, PLACE_POINT, 16);
	const card = page.getByTestId('place-card');
	await expect(card).toContainText('Current Fish & Oyster');
	await expect(card).toContainText('Restaurant');
	await expect(card.getByTestId('place-status')).toHaveText('Closed');
	await expect(card.getByTestId('place-reason')).toHaveText('Closed: OSM mark 2025-11-21');
	await card.getByText('Each vote').click();
	await expect(card.getByTestId('place-votes')).toContainText('Overture signals: open 2026-10-13');
	// Google Maps: a normal link for a tap, to the public Maps URL, with no referrer.
	const maps = card.getByTestId('google-maps-link');
	await expect(maps).toHaveAttribute('target', '_blank');
	await expect(maps).toHaveAttribute('rel', 'noopener noreferrer');
	const href = await maps.getAttribute('href');
	const u = new URL(href!);
	expect(u.origin + u.pathname).toBe('https://www.google.com/maps/search/');
	expect(u.searchParams.get('api')).toBe('1');
	expect(u.searchParams.get('query')).toBe('Current Fish & Oyster, 279 E 300 S, Salt Lake City, UT');
	// The person's own vote.
	await card.getByRole('button', { name: 'Mark open' }).click();
	await expect(card.getByTestId('place-status')).toHaveText('Open');
	await expect(card.getByTestId('place-reason')).toHaveText('Open: marked by you 2026-11-15');
	await expect(card.getByRole('button', { name: 'Mark open' })).toHaveAttribute('aria-pressed', 'true');
	// The map shows the new status at once.
	await expect
		.poll(() =>
			page.evaluate(() => {
				const m = (window as unknown as { __scoutMap: { map: { querySourceFeatures(s: string): { id?: number; properties: { status?: string } }[] } } }).__scoutMap.map;
				return m.querySourceFeatures('places').find((f) => f.id === 501)?.properties.status;
			})
		)
		.toBe('open');
	await card.getByRole('button', { name: 'Mark closed' }).click();
	await expect(card.getByTestId('place-reason')).toHaveText('Closed: marked by you 2026-11-15');
	await card.getByRole('button', { name: 'Clear my mark' }).click();
	await expect(card.getByTestId('place-reason')).toHaveText('Closed: OSM mark 2025-11-21');
	expect(rec.votes.map((v) => v.body)).toEqual([{ status: 'open' }, { status: 'closed' }, { status: null }]);
	// Each vote is a change request with the CSRF header.
	expect(rec.votes.every((v) => v.csrf !== null)).toBe(true);
	expect(await page.locator('img').count()).toBe(0);
	await noHorizontalScroll(page);
	expectOnlyAllowedHosts(net, baseURL!);
});

// A 1x1 PNG. The tests serve it for each place photo.
const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==', 'base64');

/** Answer the photo routes of place 501: a search that waits once, 3 photos, photo 1 loads on an arrow. */
async function mockPhotos(ctx: BrowserContext) {
	const rec = { calls: [] as string[], csrf: [] as (string | null)[] };
	let gets = 0;
	let asked1 = false;
	const authors = (i: number) => [{ name: `Ann ${i}`, uri: 'https://maps.google.com/maps/contrib/9' }];
	const ready = () => ({
		place_id: 501,
		state: 'ready',
		reason: null,
		attribution: 'Google Maps',
		photos: [0, 1, 2].map((i) => {
			const state = i === 0 || (i === 1 && asked1) ? 'ready' : 'idle';
			return { index: i, state, src: state === 'ready' ? `/api/places/501/photos/${i}/image?v=7` : null, width: 1600, height: 1200, authors: authors(i) };
		})
	});
	await ctx.route(/\/api\/places\/501\/photos/, async (route: Route) => {
		const req = route.request();
		const path = new URL(req.url()).pathname;
		rec.calls.push(`${req.method()} ${path}`);
		if (req.method() === 'POST') rec.csrf.push(req.headers()['x-csrf-token'] ?? null);
		const json = (body: unknown) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
		if (path.endsWith('/image')) return route.fulfill({ status: 200, contentType: 'image/png', body: PNG });
		if (path === '/api/places/501/photos' && req.method() === 'POST') return json({ place_id: 501, state: 'pending', reason: null, photos: [], attribution: null });
		if (path === '/api/places/501/photos') return json(gets++ === 0 ? { place_id: 501, state: 'pending', photos: [] } : ready());
		if (path === '/api/places/501/photos/1' && req.method() === 'POST') {
			asked1 = true;
			return json(ready());
		}
		return route.fulfill({ status: 404, contentType: 'application/json', body: '{"detail":"No mock."}' });
	});
	return rec;
}

test('place card photos: load on open, arrows, Google attributions, app origin only', async ({ page, context, baseURL }) => {
	await mockApi(context);
	const net = await guardNetwork(context, baseURL!, 'mock');
	await mockLayers(context);
	const photos = await mockPhotos(context);
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	await openLayers(page);
	await page.locator('[data-layer="cat:restaurant"]').click();
	await page.getByTestId('layer-sheet').getByRole('button', { name: 'Close the layer list' }).click();
	await hideListings(page);
	await expect.poll(() => rendered(page, ['places-points', 'places-clusters'])).toBeGreaterThan(0);
	// The map pins ask for no photo.
	expect(photos.calls).toEqual([]);
	await tapAt(page, PLACE_POINT, 16);
	const card = page.getByTestId('place-card');
	const img = card.getByTestId('place-photo');
	await expect(img).toHaveAttribute('src', '/api/places/501/photos/0/image?v=7');
	await expect.poll(() => img.evaluate((el) => (el as HTMLImageElement).naturalWidth)).toBe(1);
	await expect(card.getByTestId('place-photo-pos')).toHaveText('1 / 3');
	const credit = card.getByTestId('place-photo-credit');
	await expect(credit.getByRole('link', { name: 'Ann 0' })).toHaveAttribute('href', 'https://maps.google.com/maps/contrib/9');
	await expect(credit.getByRole('link', { name: 'Ann 0' })).toHaveAttribute('target', '_blank');
	await expect(card.getByTestId('google-attribution')).toHaveText('Google Maps');
	// Photo 1 loads only when the person moves to it.
	expect(photos.calls).not.toContain('POST /api/places/501/photos/1');
	await card.getByRole('button', { name: 'Next photo' }).click();
	await expect(img).toHaveAttribute('src', '/api/places/501/photos/1/image?v=7');
	await expect(card.getByTestId('place-photo-pos')).toHaveText('2 / 3');
	await expect(credit.getByRole('link', { name: 'Ann 1' })).toBeVisible();
	await card.getByRole('button', { name: 'Previous photo' }).click();
	await expect(card.getByTestId('place-photo-pos')).toHaveText('1 / 3');
	expect(photos.calls.filter((c) => c === 'POST /api/places/501/photos')).toHaveLength(1);
	expect(photos.csrf.every((t) => t !== null)).toBe(true);
	await noHorizontalScroll(page);
	expectOnlyAllowedHosts(net, baseURL!);
});

test('a campground opens the place card', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await mockLayers(context);
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	await hideListings(page);
	await tapAt(page, [-111.84, 40.66], 14);
	const card = page.getByTestId('place-card');
	await expect(card).toContainText('Test Campground');
	await expect(card).toContainText('Campground');
	await expect(card.getByTestId('place-reason')).toHaveText('Open: OSM tag 2026-01-02');
	await expect(card.getByTestId('google-maps-link')).toHaveAttribute('href', /query=Test\+Campground%2C\+Brighton%2C\+UT/);
	await expect(card).toContainText('data from before 2026-11-03');
});

test('event layer: date filter and one pin for a series', async ({ page, context, baseURL }) => {
	await mockApi(context);
	const net = await guardNetwork(context, baseURL!, 'mock');
	const rec = await mockLayers(context);
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	await openLayers(page);
	const sheet = page.getByTestId('layer-sheet');
	// The event layer is off at the start. It sends no request.
	expect(rec.eventQueries).toEqual([]);
	await sheet.locator('[data-layer="events"]').click();
	await expect.poll(() => rec.eventQueries.length).toBe(1);
	// The default window: today and the next 29 days (30 days).
	const first = rec.eventQueries[0];
	const days = (Date.parse(`${first.to}T00:00:00Z`) - Date.parse(`${first.from}T00:00:00Z`)) / 86_400_000;
	expect(days).toBe(29);
	await expect(sheet.locator('[data-layer="events"]')).toHaveText(/Events \(3\)/);
	// S5: the date window is in the popover of the Events pill.
	await sheet.getByRole('button', { name: 'Close the layer list' }).click();
	const pill = (await pillOf(page, 'events'));
	await expect(pill).toHaveText('Events (3)');
	await pill.click();
	const pop = page.getByTestId('layer-popover');
	await expect(pop.getByRole('button', { name: 'Next 30 days' })).toHaveAttribute('aria-pressed', 'true');
	await expect.poll(() => rendered(page, ['events-points'])).toBeGreaterThan(0);
	// A series with 3 dates in the window is one pin with its date count.
	// The count is a symbol layer. MapLibre places symbols after the glyphs load, so poll it.
	await expect.poll(() => rendered(page, ['events-count'])).toBeGreaterThan(0);
	// The "Today" filter asks for one day.
	await pop.getByRole('button', { name: 'Today' }).click();
	await expect.poll(() => rec.eventQueries.length).toBe(2);
	expect(rec.eventQueries[1].from).toBe(rec.eventQueries[1].to);
	await expect(pop.getByTestId('event-window')).not.toContainText(' to ');
	await expect(pop).toContainText('Events (1)');
	// Custom dates: the end date never comes before the start date.
	await pop.getByRole('button', { name: 'Dates' }).click();
	await pop.getByLabel('From').fill('2026-12-01');
	await pop.getByLabel('From').dispatchEvent('change');
	await expect.poll(() => rec.eventQueries.at(-1)?.from).toBe('2026-12-01');
	expect(Date.parse(rec.eventQueries.at(-1)!.to!) >= Date.parse('2026-12-01')).toBe(true);
	// Back to 30 days: two series at one venue point. A tap lists both. Then one opens.
	await pop.getByRole('button', { name: 'Next 30 days' }).click();
	await expect(pop).toContainText('Events (3)');
	await pop.getByRole('button', { name: 'Close' }).click();
	await hideListings(page);
	await tapAt(page, EVENT_POINT, 15);
	const card = page.getByTestId('event-card');
	await expect(card.getByTestId('event-pick')).toHaveCount(2);
	await expect(card.getByTestId('event-pick').first()).toContainText('3 dates');
	await card.getByTestId('event-pick').first().click();
	await expect(card).toContainText('Hamilton');
	await expect(card.getByTestId('event-dates').locator('li')).toHaveCount(3);
	await expect(card.getByRole('heading', { name: '3 dates in this series' })).toBeVisible();
	await expect(card.getByTestId('event-time')).toContainText('Nov 20');
	for (const name of ['Event page', 'Tickets', 'Open in Google Maps']) {
		const a = card.getByRole('link', { name });
		await expect(a).toHaveAttribute('target', '_blank');
		await expect(a).toHaveAttribute('rel', 'noopener noreferrer');
	}
	// A tap on a different pin while the card is open shows the new event, not the picked one.
	await tapAt(page, EVENT_POINT_2, null);
	await expect(card.getByRole('heading', { name: 'Farmers Market' })).toBeVisible();
	await expect(card).not.toContainText('Hamilton');
	await expect(card.getByRole('button', { name: /All events here/ })).toHaveCount(0);
	// A tap on the venue with two series shows the list again.
	await tapAt(page, EVENT_POINT, null);
	await expect(card.getByTestId('event-pick')).toHaveCount(2);
	expect(await page.locator('img').count()).toBe(0);
	await noHorizontalScroll(page);
	expectOnlyAllowedHosts(net, baseURL!);
});

/** Move the mouse onto a coordinate, in two steps, so that the map gets a mouse move. */
async function hoverAt(page: Page, at: [number, number], zoom: number) {
	await page.evaluate(([c, z]) => (window as unknown as MapHandle).__scoutMap.map.jumpTo({ center: c, zoom: z }), [at, zoom] as const);
	await waitForMap(page, 'openfreemap');
	const box = (await page.getByTestId('map').boundingBox())!;
	const p = await page.evaluate((c) => (window as unknown as MapHandle).__scoutMap.map.project(c), at);
	await page.mouse.move(box.x + p.x - 1, box.y + p.y);
	await page.mouse.move(box.x + p.x, box.y + p.y);
	return { x: box.x + p.x, y: box.y + p.y };
}

test.describe('hover cards on map layers (owner, 2026-11-18)', () => {
	test.skip(() => test.info().project.name === 'phone-375', 'A phone has no hover card.');

	test('a place: name, category, status, address and the photo that the server has, then the click opens it', async ({ page, context, baseURL }) => {
		await mockApi(context);
		await guardNetwork(context, baseURL!, 'mock');
		await mockLayers(context);
		const calls: string[] = [];
		await context.route(/\/api\/places\/501\/photos/, (route) => {
			const req = route.request();
			const path = new URL(req.url()).pathname;
			calls.push(`${req.method()} ${path}`);
			if (path.endsWith('/image')) return route.fulfill({ status: 200, contentType: 'image/png', body: PNG });
			const photos = [{ index: 0, state: 'ready', src: '/api/places/501/photos/0/image?v=7', authors: [] }];
			return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ place_id: 501, state: 'ready', attribution: 'Google Maps', photos }) });
		});
		await page.goto('/');
		await waitForMap(page, 'openfreemap');
		await openLayers(page);
		await page.locator('[data-layer="cat:restaurant"]').click();
		await page.getByTestId('layer-sheet').getByRole('button', { name: 'Close the layer list' }).click();
		await hideListings(page);
		const at = await hoverAt(page, PLACE_POINT, 16);
		const peek = page.getByTestId('map-peek');
		await expect(peek).toHaveAttribute('data-kind', 'place');
		await expect(peek).toContainText('Current Fish & Oyster');
		await expect(peek).toContainText('Restaurant · Closed');
		await expect(peek).toContainText('279 E 300 S, Salt Lake City');
		await expect(peek.locator('img')).toHaveAttribute('src', '/api/places/501/photos/0/image?v=7');
		// The hover only reads the photo state. It never starts a Google search.
		expect(calls.filter((c) => c.startsWith('POST'))).toEqual([]);
		await page.mouse.click(at.x, at.y);
		await expect(peek).toHaveCount(0);
		await expect(page.getByTestId('place-card')).toContainText('Current Fish & Oyster');
	});

	test('an event: title, date and venue, then the click opens the same event', async ({ page, context, baseURL }) => {
		await mockApi(context);
		await guardNetwork(context, baseURL!, 'mock');
		const rec = await mockLayers(context);
		await page.goto('/');
		await waitForMap(page, 'openfreemap');
		await openLayers(page);
		await page.getByTestId('layer-sheet').locator('[data-layer="events"]').click();
		await expect.poll(() => rec.eventQueries.length).toBe(1);
		await page.getByTestId('layer-sheet').getByRole('button', { name: 'Close the layer list' }).click();
		await hideListings(page);
		await expect.poll(() => rendered(page, ['events-points'])).toBeGreaterThan(0);
		const at = await hoverAt(page, EVENT_POINT_2, 15);
		const peek = page.getByTestId('map-peek');
		await expect(peek).toHaveAttribute('data-kind', 'event');
		await expect(peek).toContainText('Farmers Market');
		await expect(peek).toContainText('Nov 28');
		await expect(peek).toContainText('Test Hall');
		await page.mouse.click(at.x, at.y);
		await expect(peek).toHaveCount(0);
		await expect(page.getByTestId('event-card')).toContainText('Farmers Market');
	});
});
