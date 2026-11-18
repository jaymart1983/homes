// AI-11b checks (subsystem-area-intel.md row AI-11b):
// - The preset buttons show "Your rule" first, with the values of section 7.6.
// - The cluster card shows the counts, the home count, the homes for each acre and the place statuses.
// - The listing card shows "Inside cluster X" or the distance.
// - The filter sheet filters by cluster.
// - A slider change sends 1 query 300 ms after the stop.
// - A person saves and deletes a rule in the UI.
// - A stored choice of a rule or a preset gets the server values at the page start (review fix).
// The tests answer each API request. No test sends a request to a host outside the test server.
import { expect, test, type BrowserContext, type Page, type Route } from '@playwright/test';
import { closeLayers, expectOnlyAllowedHosts, guardNetwork, mockApi, noHorizontalScroll, openLayers, pillOf, recordCsp, rendered, waitForMap } from './helpers';

const CENTER: [number, number] = [-111.9, 40.75];
const YOUR_RULE = {
	categories: ['restaurant', 'fast_food', 'coffee', 'wine_bar', 'winery', 'brewery'],
	min_count: 3,
	eps_m: null,
	res_mode: 'count',
	res_dist_m: null,
	min_res_units: 1,
	min_units_acre: 3,
	include_unknown: false,
	exclude_chains: false,
	region: null,
	require_groups: [] as string[][]
};
const SUGGESTED = { ...YOUR_RULE, categories: ['restaurant', 'coffee', 'wine_bar', 'winery', 'brewery'], min_count: 4, res_mode: 'density', exclude_chains: true };

function rule(id: number, name: string, extra: Record<string, unknown> = {}) {
	return { id, name, intent: 'live_near', color: '#2E7D32', preset: true, params: YOUR_RULE, stored: null, ...extra };
}

function controls(rules: unknown[]) {
	return {
		presets: [
			{ key: 'your_rule', name: 'Your rule', params: YOUR_RULE },
			{ key: 'suggested', name: 'Suggested', params: SUGGESTED }
		],
		rules,
		groups: [
			{ key: 'restaurant', label: 'Restaurant', categories: ['restaurant'] },
			{ key: 'coffee', label: 'Coffee shop', categories: ['coffee'] },
			{ key: 'wine', label: 'Wine bar', categories: ['wine_bar', 'winery'] },
			{ key: 'brewery', label: 'Brewery', categories: ['brewery'] },
			{ key: 'fast_food', label: 'Fast food', categories: ['fast_food'] }
		],
		areas: [
			{ id: 1, name: 'Salt Lake City', region: 'utah', block_m: 240 },
			{ id: 2, name: 'Lehi', region: 'utah', block_m: 150 },
			{ id: 3, name: 'Boise area, Ada County', region: 'boise', block_m: 120 }
		],
		limits: { max_rules: 20 }
	};
}

const d = 0.004;
const CLUSTERS = {
	type: 'FeatureCollection',
	features: [
		{
			type: 'Feature',
			id: 'a1:0',
			geometry: {
				type: 'Polygon',
				coordinates: [[[CENTER[0] - d, CENTER[1] - d], [CENTER[0] + d, CENTER[1] - d], [CENTER[0] + d, CENTER[1] + d], [CENTER[0] - d, CENTER[1] + d], [CENTER[0] - d, CENTER[1] - d]]]
			},
			properties: {
				id: 'a1:0',
				area: 'Salt Lake City',
				eps_m: 240,
				n_places: 4,
				counts: { restaurant: 2, fast_food: 0, coffee: 1, wine: 0, brewery: 1 },
				homes: 131,
				acres: 65.3,
				units_per_acre: 2.006,
				length_m: 353,
				lat: CENTER[1],
				lon: CENTER[0],
				place_ids: [11, 12, 13, 14]
			}
		}
	]
};

const PLACES = {
	places: [
		{ id: 11, name: 'Corner Grill', category: 'restaurant', chain: false, status: 'open', reason: 'overture_open', reason_text: 'Overture marks the place as open.', lat: 40.75, lon: -111.9 },
		{ id: 12, name: 'Old Diner', category: 'restaurant', chain: false, status: 'closed', reason: 'person', reason_text: 'A person marked the place closed. This vote wins over each source.', lat: 40.75, lon: -111.9 },
		{ id: 13, name: 'Bean Bar', category: 'coffee', chain: true, status: 'open', reason: 'osm_open', reason_text: 'OpenStreetMap marks the place as open.', lat: 40.75, lon: -111.9 },
		{ id: 14, name: 'Hop House', category: 'brewery', chain: false, status: 'unknown', reason: 'no_vote', reason_text: 'No source gives a status for the place.', lat: 40.75, lon: -111.9 }
	]
};

interface Rec {
	queries: { at: number; body: Record<string, unknown> }[];
	changes: { method: string; path: string; body: unknown; csrf: string | null }[];
	distanceLoads: number;
	controlLoads: number;
}

/** Answer the AI-11b routes. Each other /api/ path goes to mockApi (helpers.ts). */
async function mockClusters(ctx: BrowserContext, extraRules: unknown[] = [], suggested: Record<string, unknown> = SUGGESTED): Promise<Rec> {
	const rec: Rec = { queries: [], changes: [], distanceLoads: 0, controlLoads: 0 };
	let rules: unknown[] = [rule(1, 'Your rule'), rule(2, 'Suggested', { params: suggested, color: '#00838F' }), ...extraRules];
	await ctx.route(/\/api\/(clusters|listings\/\d+\/clusters)/, async (route: Route) => {
		const url = new URL(route.request().url());
		const path = url.pathname;
		const method = route.request().method();
		const json = (status: number, body: unknown) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
		if (path === '/api/clusters/controls') {
			rec.controlLoads++;
			return json(200, controls(rules));
		}
		if (path === '/api/clusters/query') {
			rec.queries.push({ at: Date.now(), body: route.request().postDataJSON() });
			return json(200, CLUSTERS);
		}
		if (path === '/api/clusters/places') return json(200, PLACES);
		if (path === '/api/clusters/listing-distances') {
			rec.distanceLoads++;
			return json(200, { live_near: { '1': 320 }, avoid: { '1': 0, '3': 150 }, max_m: 800 });
		}
		if (path === '/api/listings/1/clusters') {
			return json(200, {
				clusters: [
					{ rule_id: 1, rule_name: 'Your rule', intent: 'live_near', color: '#2E7D32', cluster_id: 'a1:0', n_places: 4, inside: true, distance_m: 0 },
					{ rule_id: 9, rule_name: 'Night out', intent: 'avoid', color: '#B91C1C', cluster_id: 'a1:3', n_places: 12, inside: false, distance_m: 320 }
				]
			});
		}
		if (path.startsWith('/api/clusters/rules')) {
			const body = method === 'DELETE' ? null : route.request().postDataJSON();
			rec.changes.push({ method, path, body, csrf: route.request().headers()['x-csrf-token'] ?? null });
			if (method === 'DELETE') {
				rules = rules.filter((r) => (r as { id: number }).id !== 9);
				return route.fulfill({ status: 204, body: '' });
			}
			const { name, intent, color, ...params } = body as Record<string, unknown>;
			const id = method === 'PUT' ? Number(path.split('/').pop()) : 9;
			const saved = { id, name, intent, color, preset: id < 9, params, stored: null };
			rules = rules.some((r) => (r as { id: number }).id === id) ? rules.map((r) => ((r as { id: number }).id === id ? saved : r)) : [...rules, saved];
			return json(method === 'POST' ? 201 : 200, saved);
		}
		return route.fallback();
	});
	return rec;
}

type MapHandle = { __scoutMap: { map: { jumpTo(o: unknown): void; project(c: [number, number]): { x: number; y: number } } } };

async function tapAt(page: Page, at: [number, number], zoom: number) {
	await page.evaluate(([c, z]) => (window as unknown as MapHandle).__scoutMap.map.jumpTo({ center: c, zoom: z }), [at, zoom] as const);
	await waitForMap(page, 'openfreemap');
	const box = await page.getByTestId('map').boundingBox();
	const p = await page.evaluate((c) => (window as unknown as MapHandle).__scoutMap.map.project(c), at);
	await page.mouse.click(box!.x + p.x, box!.y + p.y);
}

/** S5: Layers turns the cluster layer on. Then the Clusters pill opens the cluster controls. */
async function turnOnClusters(page: Page) {
	await openLayers(page);
	await page.getByTestId('layer-sheet').locator('[data-layer="clusters"]').click();
	await page.getByTestId('layer-sheet').getByRole('button', { name: 'Close the layer list' }).click();
	await expect((await pillOf(page, 'clusters'))).toBeVisible();
}

async function openClusters(page: Page) {
	if ((await (await pillOf(page, 'clusters')).count()) === 0) await turnOnClusters(page);
	await (await pillOf(page, 'clusters')).click();
	await expect(page.getByTestId('cluster-sheet')).toBeVisible();
	await expect(page.getByTestId('cluster-presets').locator('button').first()).toBeVisible();
}

test.beforeEach(async ({ page }) => {
	await recordCsp(page);
	await page.addInitScript(() => {
		try {
			if (!sessionStorage.getItem('ai11b-clean')) {
				localStorage.removeItem('scout.clusters');
				localStorage.removeItem('scout.listing-filters');
				sessionStorage.setItem('ai11b-clean', '1');
			}
		} catch {
			// The test then starts with the stored choice.
		}
	});
});

test('presets: "Your rule" is first with the design values', async ({ page, context, baseURL }) => {
	await mockApi(context);
	const net = await guardNetwork(context, baseURL!, 'mock');
	const rec = await mockClusters(context);
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	// The layer is off at the start. No query goes out before the person turns it on in Layers.
	await expect((await pillOf(page, 'clusters'))).toHaveCount(0);
	await page.waitForTimeout(500);
	expect(rec.queries).toEqual([]);
	await openClusters(page);
	await expect.poll(() => rec.queries.length).toBe(1);
	expect(rec.queries[0].body).toEqual(YOUR_RULE);
	await expect((await pillOf(page, 'clusters'))).toHaveText('Clusters (1)');
	await openClusters(page);
	const sheet = page.getByTestId('cluster-sheet');
	await expect(page.getByTestId('cluster-presets').locator('button')).toHaveText(['Your rule', 'Suggested']);
	await expect(page.getByTestId('cluster-presets').locator('button').first()).toHaveAttribute('aria-pressed', 'true');
	// The five check boxes in the design order. "Your rule" has all five.
	const boxes = page.getByTestId('cluster-categories').locator('label');
	await expect(boxes).toHaveText(['Restaurant', 'Coffee shop', 'Wine bar', 'Brewery', 'Fast food']);
	for (const label of ['Restaurant', 'Coffee shop', 'Wine bar', 'Brewery', 'Fast food']) await expect(sheet.getByLabel(label, { exact: true })).toBeChecked();
	await expect(sheet.getByLabel('Minimum count')).toHaveValue('3');
	await expect(page.getByTestId('cluster-distance')).toHaveText('1 block');
	await expect(page.getByTestId('cluster-block')).toHaveAttribute('aria-pressed', 'true');
	await expect(sheet.getByLabel('Open status')).toHaveValue('open');
	await expect(sheet.getByLabel('No chains')).not.toBeChecked();
	await expect(sheet.getByLabel('Homes nearby')).toHaveValue('count');
	// "Suggested": 4 places, no fast food, no chains, homes per acre.
	await page.getByTestId('cluster-presets').getByText('Suggested').click();
	await expect.poll(() => rec.queries.length).toBe(2);
	expect(rec.queries[1].body).toEqual(SUGGESTED);
	await expect(sheet.getByLabel('Fast food', { exact: true })).not.toBeChecked();
	await expect(sheet.getByLabel('No chains')).toBeChecked();
	await noHorizontalScroll(page);
	expectOnlyAllowedHosts(net, baseURL!);
});

test('a slider change sends 1 query 300 ms after the stop', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	const rec = await mockClusters(context);
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	await openClusters(page);
	await expect.poll(() => rec.queries.length).toBe(1);
	// Move the slider in 8 steps, 40 ms apart. Return the time of the last step.
	const stopped = await page.getByTestId('cluster-slider').evaluate(async (el) => {
		const input = el as HTMLInputElement;
		for (let v = 100; v <= 240; v += 20) {
			input.value = String(v);
			input.dispatchEvent(new Event('input', { bubbles: true }));
			await new Promise((r) => setTimeout(r, 40));
		}
		return Date.now() - 40;
	});
	await expect(page.getByTestId('cluster-distance')).toHaveText('240 m');
	await page.waitForTimeout(1200);
	expect(rec.queries.length).toBe(2);
	expect(rec.queries[1].body).toEqual({ ...YOUR_RULE, eps_m: 240 });
	const wait = rec.queries[1].at - stopped;
	expect(wait).toBeGreaterThanOrEqual(290);
	expect(wait).toBeLessThan(900);
	// "1 block for this area" goes back to the area distance with one more query.
	await page.getByTestId('cluster-block').click();
	await expect.poll(() => rec.queries.length).toBe(3);
	expect(rec.queries[2].body.eps_m).toBeNull();
	await page.waitForTimeout(600);
	expect(rec.queries.length).toBe(3);
});

test('cluster card: counts, homes, homes per acre and place statuses', async ({ page, context, baseURL }) => {
	await mockApi(context);
	const net = await guardNetwork(context, baseURL!, 'mock');
	await mockClusters(context);
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	await openClusters(page);
	await expect((await pillOf(page, 'clusters'))).toHaveText('Clusters (1)');
	await closeLayers(page);
	await page.evaluate((c) => (window as unknown as MapHandle).__scoutMap.map.jumpTo({ center: c, zoom: 15 }), CENTER);
	await expect.poll(() => rendered(page, ['amenity-clusters-fill'])).toBeGreaterThan(0);
	await tapAt(page, CENTER, 15);
	const card = page.getByTestId('cluster-card');
	await expect(card).toContainText('Your rule · Salt Lake City');
	await expect(card.locator('h2')).toHaveText('4 places');
	const facts = card.getByTestId('cluster-facts');
	await expect(facts).toContainText('Restaurants2');
	await expect(facts).toContainText('Coffee shops1');
	await expect(facts).toContainText('Breweries1');
	await expect(facts).not.toContainText('Fast food');
	await expect(card.getByTestId('cluster-homes')).toHaveText('131');
	await expect(card.getByTestId('cluster-density')).toHaveText('2.0');
	await expect(facts).toContainText('353 m');
	const rows = card.getByTestId('cluster-places').locator('li');
	await expect(rows).toHaveCount(4);
	await expect(rows.nth(0)).toContainText('Corner Grill');
	await expect(rows.nth(0)).toContainText('Open');
	await expect(rows.nth(0)).toContainText('Overture');
	await expect(rows.nth(1)).toContainText('Closed');
	await expect(rows.nth(1)).toContainText('marked by a person');
	await expect(rows.nth(1).locator('.pill')).toHaveAttribute('title', /A person marked the place closed/);
	await expect(rows.nth(3)).toContainText('Status unknown');
	await noHorizontalScroll(page);
	expectOnlyAllowedHosts(net, baseURL!);
});

test('a person saves and deletes a rule in the UI', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	const rec = await mockClusters(context);
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	await openClusters(page);
	const sheet = page.getByTestId('cluster-sheet');
	await sheet.getByLabel('Fast food', { exact: true }).uncheck();
	await sheet.getByRole('button', { name: 'Avoid' }).click();
	await page.getByTestId('cluster-rule-name').fill('Night out');
	await page.getByTestId('cluster-save').click();
	await expect(sheet.getByRole('status')).toHaveText('Rule saved.');
	expect(rec.changes).toHaveLength(1);
	expect(rec.changes[0].method).toBe('POST');
	expect(rec.changes[0].csrf).not.toBeNull();
	expect(rec.changes[0].body).toMatchObject({ name: 'Night out', intent: 'avoid', color: '#B91C1C', min_count: 3 });
	expect((rec.changes[0].body as { categories: string[] }).categories).not.toContain('fast_food');
	// The saved rule is a button after the two presets.
	await expect(page.getByTestId('cluster-presets').locator('button')).toHaveText(['Your rule', 'Suggested', 'Night out']);
	await expect(page.getByTestId('cluster-presets').locator('button').nth(2)).toHaveAttribute('aria-pressed', 'true');
	await page.getByTestId('cluster-delete').click();
	await expect(sheet.getByRole('status')).toHaveText('Rule deleted.');
	expect(rec.changes[1]).toMatchObject({ method: 'DELETE', path: '/api/clusters/rules/9' });
	await expect(page.getByTestId('cluster-presets').locator('button')).toHaveText(['Your rule', 'Suggested']);
	// A save with the name of a preset changes the values of that preset (test T-C1 sets "Suggested" in this way).
	await page.getByTestId('cluster-presets').getByText('Suggested').click();
	await sheet.getByLabel('Minimum count').fill('5');
	await sheet.getByLabel('Minimum count').blur();
	await page.getByTestId('cluster-rule-name').fill('suggested');
	await page.getByTestId('cluster-save').click();
	await expect(sheet.getByRole('status')).toHaveText('Rule updated.');
	expect(rec.changes[2]).toMatchObject({ method: 'PUT', path: '/api/clusters/rules/2' });
	expect(rec.changes[2].body).toMatchObject({ name: 'Suggested', min_count: 5, exclude_chains: true });
	await expect(page.getByTestId('cluster-presets').locator('button')).toHaveText(['Your rule', 'Suggested']);
	await expect(page.getByTestId('cluster-presets').locator('button').nth(1)).toHaveAttribute('aria-pressed', 'true');
});

test('listing card: "Inside cluster X" or the distance', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await mockClusters(context);
	await page.goto('/?listing=1');
	const lines = page.getByTestId('listing-panel').getByTestId('listing-clusters').locator('li');
	await expect(lines).toHaveText(['Inside cluster Your rule', '320 m from cluster Night out']);
});

test('the filter sheet filters by cluster', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	const rec = await mockClusters(context);
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	// Listings 1 and 3 show. Listing 1 is 320 m from a Live-near cluster and inside an Avoid cluster.
	// Listing 3 is 150 m from an Avoid cluster.
	const pill = (await pillOf(page, 'listings'));
	await expect(pill).toHaveText('Listings (2)');
	await pill.click();
	const sheet = page.getByTestId('filter-sheet');
	expect(rec.distanceLoads).toBe(0);
	await sheet.getByLabel('Near a Live-near cluster').selectOption('400');
	await expect(page.getByTestId('filter-shown')).toHaveText('1 listings');
	await sheet.getByLabel('Near a Live-near cluster').selectOption('200');
	await expect(page.getByTestId('filter-shown')).toHaveText('0 listings');
	await sheet.getByLabel('Near a Live-near cluster').selectOption('');
	await sheet.getByLabel('Not near an Avoid cluster').selectOption('0');
	await expect(page.getByTestId('filter-shown')).toHaveText('1 listings');
	await sheet.getByLabel('Not near an Avoid cluster').selectOption('200');
	await expect(page.getByTestId('filter-shown')).toHaveText('0 listings');
	await page.keyboard.press('Escape');
	await expect((await pillOf(page, 'listings'))).toHaveAttribute('data-changed', '1');
	expect(rec.distanceLoads).toBe(1);
});

/** Put a cluster choice into the browser storage before the page starts, as an earlier visit does. */
async function storeChoice(page: Page, choice: Record<string, unknown>) {
	await page.addInitScript((c) => {
		// One time only: a reload keeps the choice that the page or the test stored after the start.
		if (sessionStorage.getItem('ai11b-choice')) return;
		sessionStorage.setItem('ai11b-choice', '1');
		localStorage.setItem('scout.clusters', JSON.stringify(c));
	}, choice);
}

function storedChoice(page: Page): Promise<Record<string, unknown>> {
	return page.evaluate(() => JSON.parse(localStorage.getItem('scout.clusters') ?? '{}') as Record<string, unknown>);
}

test('a stale stored rule gets the server values at the page start, with 1 query', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	// The other person changed the rule "Night out" on another device: 5 places, intent Avoid.
	const server = { ...YOUR_RULE, min_count: 5, exclude_chains: true };
	const rec = await mockClusters(context, [rule(9, 'Night out', { preset: false, params: server, intent: 'avoid', color: '#B91C1C' })]);
	await storeChoice(page, { on: true, active: 'rule:9', params: { ...YOUR_RULE, min_count: 2 }, intent: 'live_near', color: '#2E7D32' });
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	// The controls load at the page start, because the layer is on. The sheet is closed.
	await expect.poll(() => rec.queries.length).toBe(1);
	expect(rec.controlLoads).toBe(1);
	expect(rec.queries[0].body).toEqual(server);
	await page.waitForTimeout(700);
	expect(rec.queries.length).toBe(1);
	expect(await storedChoice(page)).toMatchObject({ on: true, active: 'rule:9', params: server, intent: 'avoid', color: '#B91C1C' });
	await openClusters(page);
	const sheet = page.getByTestId('cluster-sheet');
	await expect(page.getByTestId('cluster-presets').getByText('Night out')).toHaveAttribute('aria-pressed', 'true');
	await expect(sheet.getByLabel('Minimum count')).toHaveValue('5');
	await expect(sheet.getByLabel('No chains')).toBeChecked();
	await expect(sheet.getByRole('button', { name: 'Avoid' })).toHaveAttribute('aria-pressed', 'true');
	expect(rec.controlLoads).toBe(1);
	expect(rec.queries.length).toBe(1);
});

test('a stale stored preset gets the values of its seeded rule', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	// Test T-C1 changed "Suggested" to 5 homes for each acre. This browser has the old values.
	const server = { ...SUGGESTED, min_units_acre: 5 };
	const stale = { active: 'preset:suggested', params: SUGGESTED, intent: 'live_near', color: '#00838F' };
	const rec = await mockClusters(context, [], server);
	await storeChoice(page, { on: true, ...stale });
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	await expect.poll(() => rec.queries.length).toBe(1);
	expect(rec.queries[0].body).toEqual(server);
	expect(await storedChoice(page)).toMatchObject({ active: 'preset:suggested', params: server });
	// The layer is off: no query and no control load at the start.
	// Layers turns it on: 1 control load, then 1 query with the server values.
	await page.evaluate((c) => localStorage.setItem('scout.clusters', JSON.stringify(c)), { on: false, ...stale });
	await page.reload();
	await waitForMap(page, 'openfreemap');
	expect(rec.controlLoads).toBe(1);
	await openClusters(page);
	await expect(page.getByTestId('cluster-presets').getByText('Suggested')).toHaveAttribute('aria-pressed', 'true');
	await expect.poll(async () => (await storedChoice(page)).params).toEqual(server);
	await expect.poll(() => rec.queries.length).toBe(2);
	expect(rec.queries[1].body).toEqual(server);
	await page.waitForTimeout(500);
	expect(rec.queries.length).toBe(2);
	expect(rec.controlLoads).toBe(2);
});

test('a stored rule that does not exist becomes a custom rule', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	const rec = await mockClusters(context);
	const mine = { ...YOUR_RULE, min_count: 4 };
	await storeChoice(page, { on: true, active: 'rule:77', params: mine, intent: 'avoid', color: '#B91C1C' });
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	await expect.poll(() => rec.queries.length).toBe(1);
	expect(rec.queries[0].body).toEqual(mine);
	await expect.poll(async () => (await storedChoice(page)).active).toBe('custom');
	expect(await storedChoice(page)).toMatchObject({ params: mine, intent: 'avoid' });
	await openClusters(page);
	await expect(page.getByTestId('cluster-presets').locator('button[aria-pressed="true"]')).toHaveCount(0);
	// A choice with the server values stays as it is, with 1 query.
	await page.evaluate((c) => localStorage.setItem('scout.clusters', JSON.stringify(c)), { on: true, active: 'preset:your_rule', params: YOUR_RULE, intent: 'live_near', color: null });
	await page.reload();
	await waitForMap(page, 'openfreemap');
	await expect.poll(() => rec.queries.length).toBe(2);
	expect(rec.queries[1].body).toEqual(YOUR_RULE);
	await page.waitForTimeout(700);
	expect(rec.queries.length).toBe(2);
	expect(await storedChoice(page)).toMatchObject({ active: 'preset:your_rule', color: null });
});
