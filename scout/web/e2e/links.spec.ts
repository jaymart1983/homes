// DL-01 browser checks: each deep link form of PLAN.md section 7.5 opens the right view.
// A login keeps the target. The link page replaces its history entry. A bad link shows a message.
// The test server serves index.html for each link path (SpaStaticFiles of the app). The tests answer /api/.
import { expect, test, type BrowserContext, type Route } from '@playwright/test';
import { cspViolations, expectOnlyAllowedHosts, guardNetwork, mockApi, recordCsp } from './helpers';

const MILLCREEK = {
	id: 21,
	slug: 'millcreek',
	name: 'Millcreek',
	kind: 'city',
	region: 'utah',
	parent_id: null,
	collect: false,
	label_lat: 40.69,
	label_lon: -111.85,
	west: -111.9,
	south: 40.66,
	east: -111.8,
	north: 40.72
};

const PLACES: Record<number, unknown> = {
	10: { id: 10, name: 'Test Campground', category: 'campground', status: 'open', address_line: null, city: 'Brighton', state: 'UT', review_state: 'accepted', lat: 40.66, lon: -111.84, hidden: false, on_map: true },
	11: { id: 11, name: 'Corner Bakery', category: 'restaurant', status: 'open', address_line: '5 Main St', city: 'Sandy', state: 'UT', review_state: 'accepted', lat: 40.57, lon: -111.86, hidden: false, on_map: false }
};

const EVENT = {
	id: 4,
	title: 'Farmers market',
	category: 'market',
	starts_at: '2026-11-21T16:00:00Z',
	ends_at: null,
	all_day: false,
	tz: 'America/Denver',
	status: 'scheduled',
	review_state: 'unreviewed',
	venue_text: 'Town square',
	venue_place_id: null,
	venue_name: null,
	city_area_name: 'Millcreek',
	lat: 40.69,
	lon: -111.85,
	hidden: false,
	ai_added: true
};

const SUBMISSION = {
	id: 6,
	client: 'gemini',
	state: 'partly_applied',
	outcome_code: null,
	kind_hint: 'periodic',
	created_at: '2026-11-14T10:00:00Z',
	processed_at: '2026-11-14T10:01:00Z',
	author_user_id: 2,
	author_name: 'Anna',
	untrusted_summary: '<img src=x onerror=alert(1)> We like the school.',
	source_count: 1,
	items: [
		{ seq: 0, action: 'note', decision: 'auto', result: 'applied', target_type: null, target_id: null, review_item_id: null, review_state: null },
		{ seq: 1, action: 'field_correction', decision: 'review', result: 'review', target_type: 'listing', target_id: 1, review_item_id: 9, review_state: 'open' }
	],
	notes: [{ id: 77, kind: 'session_summary', title: 'School visit' }]
};

/** Answer the deep link routes and the areas. mockApi answers each other /api/ path. */
async function mockLinks(ctx: BrowserContext) {
	const paths: string[] = [];
	await ctx.route(/\/api\/(links|areas)/, async (route: Route) => {
		const path = new URL(route.request().url()).pathname;
		paths.push(path);
		const json = (status: number, body: unknown) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
		if (path === '/api/areas') return json(200, { areas: [MILLCREEK] });
		const place = /^\/api\/links\/place\/(\d+)$/.exec(path);
		if (place && PLACES[Number(place[1])]) return json(200, { place: PLACES[Number(place[1])] });
		if (path === '/api/links/event/4') return json(200, { event: EVENT });
		if (path === '/api/links/submission/6') return json(200, { submission: SUBMISSION });
		return json(404, { detail: 'The record does not exist.' });
	});
	return paths;
}

async function setup(context: BrowserContext, baseURL: string, signedIn = true) {
	const api = await mockApi(context, { signedIn });
	const net = await guardNetwork(context, baseURL, 'mock');
	const paths = await mockLinks(context);
	return { api, net, paths };
}

test.beforeEach(async ({ page }) => {
	await recordCsp(page);
});

test('a login keeps the target of a listing link', async ({ page, context, baseURL }) => {
	const { net } = await setup(context, baseURL!, false);
	await page.goto('/l/1');
	await expect(page.getByRole('button', { name: 'Log in' })).toBeVisible();
	await expect(page).toHaveURL(/\/l\/1$/);
	await page.getByLabel('User name').fill('owner');
	await page.getByLabel('Password').fill('a test password');
	await page.getByRole('button', { name: 'Log in' }).click();
	await page.getByLabel('Code from the authenticator app').fill('123456');
	await page.getByRole('button', { name: 'Continue' }).click();
	await expect(page).toHaveURL(/\/\?listing=1$/);
	await expect(page.getByTestId('listing-panel')).toContainText('1 Test St');
	expect(await cspViolations(page)).toEqual([]);
	expectOnlyAllowedHosts(net, baseURL!);
});

test('/l/<id> opens the listing panel and the Back button skips the link page', async ({ page, context, baseURL }) => {
	await setup(context, baseURL!);
	await page.goto('/feed');
	await expect(page.getByRole('heading', { name: 'Feed' })).toBeVisible();
	await page.goto('/l/1?view=photos');
	await expect(page).toHaveURL(/\/\?listing=1&view=photos$/);
	await expect(page.getByTestId('listing-panel')).toContainText('1 Test St');
	await page.goBack();
	await expect(page).toHaveURL(/\/feed$/);
});

test('/map with sel=listing opens the map at the point with the listing panel', async ({ page, context, baseURL }) => {
	await setup(context, baseURL!);
	await page.goto('/map?c=40.76000,-111.88000,15&layers=listings&sel=listing:1');
	await expect(page).toHaveURL(/\/\?c=40\.76,-111\.88,15&layers=listings&sel=listing:1&listing=1$/);
	await expect(page.getByTestId('listing-panel')).toContainText('1 Test St');
	const center = await page.evaluate(() => {
		const m = (window as unknown as { __scoutMap: { map: { getCenter(): { lat: number; lng: number }; getZoom(): number } } }).__scoutMap.map;
		const c = m.getCenter();
		return [c.lat, c.lng, m.getZoom()];
	});
	expect(center[0]).toBeCloseTo(40.76, 2);
	expect(center[1]).toBeCloseTo(-111.88, 2);
	expect(center[2]).toBeCloseTo(15, 0);
});

test('/p/<id> on the map selects the place', async ({ page, context, baseURL }) => {
	await setup(context, baseURL!);
	await page.goto('/p/10');
	await expect(page).toHaveURL(/\/\?c=40\.66000,-111\.84000,15&layers=campgrounds&sel=place:10$/);
	await expect(page.getByText('Test Campground')).toBeVisible();
});

test('/p/<id> that the map does not show opens the place page', async ({ page, context, baseURL }) => {
	await setup(context, baseURL!);
	await page.goto('/p/11');
	await expect(page.getByTestId('place-name')).toHaveText('Corner Bakery');
	await expect(page).toHaveURL(/\/p\/11$/);
	await expect(page.getByTestId('point-on-map')).toHaveAttribute('href', '/?c=40.57000,-111.86000,15');
});

test('/e/<id> opens the event page', async ({ page, context, baseURL }) => {
	await setup(context, baseURL!);
	await page.goto('/e/4');
	await expect(page.getByTestId('event-title')).toHaveText('Farmers market');
	await expect(page.getByTestId('event-when')).toContainText('November 21, 2026');
	await expect(page.getByTestId('event-ai-added')).toHaveText('AI added, not reviewed');
	await expect(page.getByRole('link', { name: 'Add note' })).toHaveAttribute('href', '/plan?add=event:4');
	expect(await page.locator('img').count()).toBe(0);
});

test('/a/<slug> fits the map to the area', async ({ page, context, baseURL }) => {
	await setup(context, baseURL!);
	await page.goto('/a/millcreek');
	await expect(page).toHaveURL(/\/\?sel=area:millcreek$/);
	await expect
		.poll(async () =>
			page.evaluate(() => {
				const m = (window as unknown as { __scoutMap?: { map: { getCenter(): { lat: number; lng: number } } | null } }).__scoutMap?.map;
				if (!m) return null;
				const c = m.getCenter();
				return [Math.round(c.lat * 100) / 100, Math.round(c.lng * 100) / 100];
			})
		)
		.toEqual([40.69, -111.85]);
});

test('/n/<id> opens the Plan page with the note', async ({ page, context, baseURL }) => {
	await setup(context, baseURL!);
	await page.goto('/n/313');
	await expect(page).toHaveURL(/\/plan\?note=313$/);
	await expect(page.getByRole('heading', { name: 'Scouting plan' })).toBeVisible();
});

test('/s/<id> opens the submission page with the text as plain text', async ({ page, context, baseURL }) => {
	await setup(context, baseURL!);
	await page.goto('/s/6');
	const view = page.getByTestId('submission-view');
	await expect(page.getByTestId('submission-state')).toContainText('Partly applied');
	await expect(view).toContainText('From Anna through Gemini');
	await expect(page.getByTestId('submission-items')).toContainText('field correction: review');
	await expect(page.getByTestId('submission-notes').getByRole('link', { name: 'School visit' })).toHaveAttribute('href', '/n/77');
	await expect(view.getByRole('link', { name: 'Open the Review list' })).toBeVisible();
	await view.getByText('Text from the AI app').click();
	await expect(page.getByTestId('submission-text')).toHaveText('<img src=x onerror=alert(1)> We like the school.');
	expect(await page.locator('img').count()).toBe(0);
	// The note link of the submission page opens the Plan page.
	await page.getByTestId('submission-notes').getByRole('link', { name: 'School visit' }).click();
	await expect(page).toHaveURL(/\/plan\?note=77$/);
});

for (const path of ['/l/abc', '/l/0', '/a/Bad_Slug', '/n/-4']) {
	test(`a bad link ${path} shows a message`, async ({ page, context, baseURL }) => {
		await setup(context, baseURL!);
		await page.goto(path);
		await expect(page.getByTestId('link-error')).toContainText('not valid');
	});
}

test('a link to a missing record shows the server message', async ({ page, context, baseURL }) => {
	await setup(context, baseURL!);
	await page.goto('/e/999');
	await expect(page.getByTestId('link-error')).toContainText('does not exist');
});
