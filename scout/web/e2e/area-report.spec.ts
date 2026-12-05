// AI-8b checks (subsystem-area-intel.md row AI-8b):
// - The report shows three bands, the stale label, the source list with the outcomes of section 3.2,
//   the empty-permit text and the links.
// - The parcel polygon and the activity items draw on the map for the open listing.
// - The drawer shows the raw attributes.
// - The status line shows "Waiting for tomorrow" for queued_next_day.
// - Review finding: a fresh older report that covers a request shows after a narrow refresh.
// The tests answer each API request. No test sends a request to a host outside the test server.
import { expect, test, type BrowserContext, type Page, type Route } from '@playwright/test';
import { cspViolations, expectOnlyAllowedHosts, guardNetwork, mockApi, noHorizontalScroll, recordCsp, waitForMap } from './helpers';

const AT: [number, number] = [-111.88, 40.76];
const EMPTY_TEXT = 'No record in this source. This does not prove that no permit exists. Check the city permit search.';
const OUTCOMES = ['ok', 'empty', 'error', 'truncated', 'cached', 'off', 'denied', 'blocked', 'budget'];
const PORTAL = 'https://www.redfin.com/UT/Salt-Lake-City/1-Test-St-84101/home/1';

function item(id: number, extra: Record<string, unknown>) {
	return {
		item_type: 'activity',
		item_id: id,
		part: 'activity',
		layer_key: 'slc_closures',
		kind: 'closure',
		relation: 'nearby',
		distance_m: 100,
		band_mi: 0.25,
		permit_number: null,
		title: `Item ${id}`,
		description: null,
		status: null,
		agency: null,
		plan_name: null,
		land_use: null,
		starts_on: null,
		ends_on: null,
		hearing_on: null,
		full_closure: null,
		start_year: null,
		value_usd: null,
		link_url: null,
		source_stale: false,
		...extra
	};
}

const ITEMS = [
	item(1, { title: 'Lane closure on 900 E', distance_m: 85, full_closure: true, starts_on: '2026-11-10', ends_on: '2026-11-20' }),
	item(2, { item_type: 'permit', layer_key: 'slc_bldg_permits', kind: 'building', title: 'Residential', permit_number: 'BLD2026-00077', description: 'New garage', distance_m: 300, source_stale: true }),
	item(3, { kind: 'road_project', layer_key: 'udot_projects', title: 'I-80 bridge work', band_mi: 0.5, distance_m: 700, link_url: 'https://www.udot.utah.gov/projectpages/f?p=250:2007:0::NO:2007:P2007_EPM_PROJ_XREF_NO:12345' }),
	item(4, { kind: 'development', layer_key: 'slc_petitions', title: 'Rezone petition', band_mi: 1, distance_m: 1500, hearing_on: '2026-12-02', link_url: PORTAL }),
	item(5, { item_type: 'plan', part: 'plan', kind: 'future_land_use', layer_key: 'slc_flu', title: 'Low density residential', land_use: 'Low density residential', distance_m: 0 }),
	item(6, { item_type: 'plan', part: 'plan', kind: 'rtp_project', layer_key: 'wfrc_rtp', title: 'Transit line phase 3', plan_name: 'WFRC RTP', start_year: 2043, band_mi: 1, distance_m: 1200 }),
	item(7, { item_type: 'plan', part: 'plan', kind: 'tip_project', layer_key: 'wfrc_tip_lines', title: 'Widen 900 E', plan_name: 'WFRC TIP', start_year: 2028, band_mi: 0.5, distance_m: 600 }),
	item(8, { item_type: 'plan', part: 'plan', kind: 'cip_project', layer_key: 'mag_roadway', title: 'Trail link', plan_name: 'City plan', band_mi: 1, distance_m: 1400, source_stale: true })
];

function report(extra: Record<string, unknown> = {}) {
	return {
		report_id: 50,
		listing_id: 1,
		state: 'partial',
		parts: ['house_permit', 'activity', 'plan', 'parcel'],
		radius_m: 1609,
		radius_mi: 1,
		trigger: 'button',
		requested_at: '2026-11-14T17:41:00Z',
		started_at: '2026-11-14T17:41:02Z',
		finished_at: '2026-11-14T17:42:00Z',
		requests_made: 14,
		refused_reason: null,
		summary: {
			house_permit: {
				status: 'empty',
				count: 0,
				text: EMPTY_TEXT,
				stale: true,
				apn: '15-13-428-019-0000',
				links: [{ area: 'ut-salt-lake-city', kind: 'permit_portal', url: 'https://aca-prod.accela.com/SLCREF/Default.aspx', search_url: 'https://aca-prod.accela.com/SLCREF/Cap/CapHome.aspx?module=Building', verified: true }]
			},
			long_range_after_year: 2031,
			failed_layers: ['l_error', 'l_denied', 'l_blocked', 'l_budget']
		},
		sources: OUTCOMES.map((o, n) => ({
			layer_key: `l_${o}`,
			outcome: o,
			http_status: o === 'error' ? 500 : o === 'blocked' ? 403 : o === 'ok' ? 200 : null,
			error_text: o === 'error' ? 'The server answered HTTP 500.' : null,
			item_count: o === 'truncated' ? 3000 : o === 'ok' ? 4 : 0,
			duration_ms: 200,
			fetched_at: '2026-11-14T17:41:30Z',
			layer_state: n === 0 ? 'stale' : 'active',
			state_note: n === 0 ? 'The city stopped the updates in 2024.' : null,
			stale: n === 0
		})),
		items: ITEMS,
		item_total: ITEMS.length,
		...extra
	};
}

const LIMITS = { daily_limit: 20, used_today: 3, remaining_today: 17, refresh_available_at: null };

const DETAIL = {
	report_id: 50,
	parcel: {
		apn: '15-13-428-019-0000',
		county_fips: '49035',
		tax_year: 2026,
		acres: 0.14,
		land_use_code: '111',
		market_value: 351800,
		land_value: 120000,
		building_value: 231800,
		taxable_value: 193490,
		tax_district: '13',
		tax_rate: 0.009611,
		year_built: 1925,
		building_sqft: 1432,
		zoning: 'R-1-5000',
		zoning_class: 'Single-family residential',
		zoning_code_url: null,
		future_land_use: 'Low density residential',
		subdivision: 'Liberty Park Addition',
		lot: '1 & 44',
		block: '3',
		legal_desc: 'LOT 1 & 44 BLK 3 LIBERTY PARK ADD',
		last_vesting_entry: null,
		layer_key: 'slco_parcels'
	},
	districts: [
		{ name: 'Salt Lake City School District', kind: 'tax_entity', rate_info: 0.004321, layer_key: 'slco_parcels' },
		{ name: 'Salt Lake County', kind: 'tax_entity', rate_info: 0.001394, layer_key: 'slco_parcels' }
	],
	documents: [{ doc_ref: '10432-1234', ref_kind: 'book_page', doc_type: 'Warranty deed', recorded_on: '2016-05-02', link_url: 'https://example.org/recorder?book=10432', layer_key: 'slco_parcels' }],
	attributes: [
		{ layer_key: 'slco_parcels', source: 'Salt Lake County GIS', attribution: 'Salt Lake County', source_url: 'https://apps.saltlakecounty.gov/x/MapServer/1', seen_at: '2026-11-14T17:41:30Z', rows: [{ parcel_id: '15134280190000', total_mkt_value: 351800, note: '<img src=x onerror=alert(1)>', empty: null }] },
		{ layer_key: 'slco_zones', source: 'Salt Lake County GIS', attribution: null, source_url: null, seen_at: '2026-11-14T17:41:31Z', rows: [{ ZONE: 'R-1-5000' }, { ZONE: 'H' }] }
	],
	links: [
		{ area: 'ut-salt-lake-city', area_name: 'Salt Lake City', kind: 'permit_portal', url: 'https://aca-prod.accela.com/SLCREF/Default.aspx', search_url: 'https://aca-prod.accela.com/SLCREF/Cap/CapHome.aspx?module=Building', verified: true },
		{ area: 'ut-salt-lake-city', area_name: 'Salt Lake City', kind: 'agendas', url: 'https://www.slc.gov/planning/public-meetings/', search_url: null, verified: false },
		{ area: 'ut-salt-lake-city', area_name: 'Salt Lake City', kind: 'general_plan', url: 'https://www.slc.gov/planning/master-plans/', search_url: null, verified: false },
		{ area: 'ut-salt-lake-county', area_name: 'Salt Lake County', kind: 'recorder_search', url: 'https://www.saltlakecounty.gov/recorder/', search_url: null, verified: false }
	]
};

const d = 0.0006;
const FEATURES = {
	type: 'FeatureCollection',
	features: [
		{ type: 'Feature', geometry: { type: 'Point', coordinates: AT }, properties: { item_type: 'listing', item_id: 1 } },
		{
			type: 'Feature',
			geometry: { type: 'MultiPolygon', coordinates: [[[[AT[0] - d, AT[1] - d], [AT[0] + d, AT[1] - d], [AT[0] + d, AT[1] + d], [AT[0] - d, AT[1] + d], [AT[0] - d, AT[1] - d]]]] },
			properties: { item_type: 'parcel', item_id: 9, title: '15-13-428-019-0000' }
		},
		{ type: 'Feature', geometry: { type: 'Point', coordinates: [AT[0] + 0.002, AT[1] + 0.001] }, properties: { item_type: 'activity', item_id: 1, kind: 'closure', title: 'Lane closure on 900 E', band_mi: 0.25, relation: 'nearby' } },
		{ type: 'Feature', geometry: { type: 'LineString', coordinates: [[AT[0] - 0.004, AT[1] + 0.002], [AT[0] + 0.004, AT[1] + 0.002]] }, properties: { item_type: 'activity', item_id: 3, kind: 'road_project', title: 'I-80 bridge work', band_mi: 0.5, relation: 'nearby' } },
		{ type: 'Feature', geometry: { type: 'LineString', coordinates: [[AT[0] - 0.004, AT[1] - 0.002], [AT[0] + 0.004, AT[1] - 0.002]] }, properties: { item_type: 'plan', item_id: 7, kind: 'tip_project', title: 'Widen 900 E', band_mi: 0.5, relation: 'nearby' } }
	]
};

interface Rec {
	posts: { body: Record<string, unknown>; csrf: string | null }[];
	gets: number;
	paths: string[];
	/** The value of ?stored= of each GET of the report. null for a GET with no value. */
	storedIds: (string | null)[];
}

interface World {
	current: unknown;
	stored: unknown;
	limits?: unknown;
	/** The answer of the next POST. Default: 202 with a queued report. */
	post?: { status: number; body: unknown };
	/** The view after the POST. */
	after?: { current: unknown; stored: unknown };
	/** Finished reports that a GET with ?stored={id} returns as the stored report. */
	byId?: Record<string, unknown>;
}

/** Answer the AI-8a and AI-8b routes of listing 1. Each other /api/ path goes to mockApi (helpers.ts). */
async function mockReport(ctx: BrowserContext, world: World): Promise<Rec> {
	const rec: Rec = { posts: [], gets: 0, paths: [], storedIds: [] };
	await ctx.route(/\/api\/listings\/1\/area-report/, async (route: Route) => {
		const path = new URL(route.request().url()).pathname;
		const method = route.request().method();
		const json = (status: number, body: unknown) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
		rec.paths.push(`${method} ${path}`);
		if (path.endsWith('/features')) return json(200, FEATURES);
		if (path.endsWith('/detail')) return json(200, DETAIL);
		if (method === 'POST') {
			rec.posts.push({ body: route.request().postDataJSON(), csrf: route.request().headers()['x-csrf-token'] ?? null });
			const answer = world.post ?? { status: 202, body: { created: true, report: report({ report_id: 51, state: 'queued', sources: [], items: [] }), limits: LIMITS } };
			if (world.after) Object.assign(world, world.after);
			return json(answer.status, answer.body);
		}
		rec.gets++;
		const storedId = new URL(route.request().url()).searchParams.get('stored');
		rec.storedIds.push(storedId);
		const stored = (storedId && world.byId?.[storedId]) || world.stored;
		return json(200, { current: world.current, stored, limits: world.limits ?? LIMITS });
	});
	return rec;
}

async function open(page: Page, context: BrowserContext, baseURL: string, world: World) {
	await recordCsp(page);
	await mockApi(context);
	const net = await guardNetwork(context, baseURL, 'mock');
	const rec = await mockReport(context, world);
	await page.goto('/?listing=1');
	await waitForMap(page, 'openfreemap');
	const section = page.getByTestId('area-report');
	await expect(section).toBeVisible();
	return { net, rec, section };
}

type MapHandle = { __scoutMap: { map: { jumpTo(o: unknown): void; getLayer(id: string): unknown; queryRenderedFeatures(o: unknown): { properties: Record<string, unknown> }[] } } };

async function drawn(page: Page, layer: string): Promise<string[]> {
	return page.evaluate((id) => {
		const m = (window as unknown as MapHandle).__scoutMap.map;
		if (!m.getLayer(id)) return [];
		return m.queryRenderedFeatures({ layers: [id] }).map((f) => `${f.properties.item_type}:${f.properties.item_id}`);
	}, layer);
}

test('report: three bands, stale label, source outcomes, empty-permit text and links', async ({ page, context, baseURL }) => {
	const { net, section } = await open(page, context, baseURL!, { current: report(), stored: report() });
	await expect(section.getByTestId('area-report-status')).toHaveText('Done with 4 failed sources');
	// The stored report has each part and the radius of the default choice. The button is a refresh.
	await expect(section.getByTestId('area-report-button')).toHaveText('Refresh');

	// Three bands, also for a band with 1 item.
	const bands = section.getByTestId('band');
	await expect(bands).toHaveCount(3);
	await expect(bands.locator('h5')).toHaveText([/^0 to 0\.25 mi \(2\)$/, /^0\.25 to 0\.5 mi \(1\)$/, /^0\.5 to 1 mi \(1\)$/]);
	await expect(bands.nth(0)).toContainText('Lane closure on 900 E');
	await expect(bands.nth(0)).toContainText('Full closure');
	await expect(bands.nth(0)).toContainText('BLD2026-00077');
	await expect(bands.nth(1)).toContainText('I-80 bridge work');
	await expect(bands.nth(1)).toContainText('0.43 mi');
	await expect(bands.nth(2)).toContainText('Rezone petition');

	// The stale label: on the house permit part, on an item of a stale source and in the source list.
	await expect(section.locator('h4', { hasText: 'Permits on this house' })).toContainText('Stale source');
	await expect(bands.nth(0).getByTestId('report-item').filter({ hasText: 'BLD2026-00077' })).toContainText('Stale source');
	await expect(bands.nth(0).getByTestId('report-item').filter({ hasText: 'Lane closure' })).not.toContainText('Stale source');

	// The empty-permit text is behind the info button. The city permit search and the parcel number show.
	await expect(section.getByTestId('permit-empty')).toContainText('No record in this source');
	const info = section.getByRole('button', { name: 'About this result' });
	await expect(info).toHaveAttribute('title', EMPTY_TEXT);
	await info.click();
	await expect(section.getByTestId('permit-empty-text')).toHaveText(EMPTY_TEXT);
	const search = section.getByTestId('permit-links').getByRole('link', { name: 'City permit search' });
	await expect(search).toHaveAttribute('href', 'https://aca-prod.accela.com/SLCREF/Cap/CapHome.aspx?module=Building');
	await expect(section.getByTestId('permit-apn')).toHaveText('15-13-428-019-0000');
	await expect(section.getByTestId('permit-links').getByRole('button', { name: 'Copy' })).toBeVisible();

	// Plans: the future land use, the near projects by start year and a closed long-range group.
	await expect(section.getByTestId('future-land-use')).toContainText('Future land use: Low density residential');
	await expect(section.getByTestId('plans').getByTestId('report-item')).toHaveCount(2);
	await expect(section.getByTestId('plans').locator('.title').first()).toContainText('Trail link');
	const far = section.getByTestId('long-range');
	await expect(far.locator('summary')).toHaveText('Long-range (after 2031) (1)');
	expect(await far.evaluate((el) => (el as HTMLDetailsElement).open)).toBe(false);
	await far.locator('summary').click();
	await expect(far).toContainText('Transit line phase 3');

	// The source list has each outcome of section 3.2. A failed source opens the list.
	const sources = section.getByTestId('report-sources');
	expect(await sources.evaluate((el) => (el as HTMLDetailsElement).open)).toBe(true);
	const rows = sources.getByTestId('report-source');
	await expect(rows).toHaveCount(9);
	expect(await rows.evaluateAll((els) => els.map((e) => e.getAttribute('data-outcome')))).toEqual(OUTCOMES);
	await expect(rows.locator('.tag:not(.warn)')).toHaveText(['OK (4)', 'Empty', 'Error (HTTP 500)', 'Truncated (3000)', 'Cached', 'Off', 'Denied', 'Blocked (HTTP 403)', 'Budget']);
	await expect(rows.nth(0)).toContainText('Stale source');
	await expect(rows.nth(0).locator('.tag.warn')).toHaveAttribute('title', 'The city stopped the updates in 2024.');
	await expect(rows.nth(1)).not.toContainText('Stale source');

	// Links: each one opens on a tap only, in a new tab, with no referrer.
	const links = section.getByTestId('report-links').locator('a');
	await expect(links).toHaveText(['City permit search', 'Agendas', 'General plan', 'Recorder search']);
	const udot = bands.nth(1).getByRole('link', { name: 'Source page' });
	await expect(udot).toHaveAttribute('href', /^https:\/\/www\.udot\.utah\.gov\/projectpages\//);
	for (const a of await section.locator('a').all()) {
		await expect(a).toHaveAttribute('target', '_blank');
		await expect(a).toHaveAttribute('rel', 'noopener noreferrer');
		await expect(a).toHaveAttribute('referrerpolicy', 'no-referrer');
	}
	// A listing portal URL of an item never becomes a link.
	await expect(bands.nth(2).locator('a')).toHaveCount(0);
	expect(await section.locator('a').evaluateAll((els) => els.filter((a) => /redfin|zillow/.test(a.getAttribute('href') ?? '')).length)).toBe(0);
	await links.first().hover();
	await page.waitForTimeout(300);

	await noHorizontalScroll(page);
	expectOnlyAllowedHosts(net, baseURL!);
	expect(await cspViolations(page)).toEqual([]);
});

test('map: the parcel polygon and the items draw for the open listing only', async ({ page, context, baseURL }) => {
	const { net } = await open(page, context, baseURL!, { current: report(), stored: report() });
	await page.evaluate((c) => (window as unknown as MapHandle).__scoutMap.map.jumpTo({ center: c, zoom: 15 }), AT);
	await waitForMap(page, 'openfreemap');
	await expect.poll(() => drawn(page, 'area-report-parcel-fill')).toEqual(['parcel:9']);
	await expect.poll(() => drawn(page, 'area-report-parcel-line')).toContain('parcel:9');
	await expect.poll(() => drawn(page, 'area-report-item-point')).toEqual(['activity:1']);
	await expect.poll(async () => [...new Set(await drawn(page, 'area-report-item-line'))].sort()).toEqual(['activity:3', 'plan:7']);
	// The listing point of the feature list is not drawn a second time.
	for (const id of ['area-report-item-point', 'area-report-parcel-fill', 'area-report-item-line']) {
		expect(await drawn(page, id)).not.toContain('listing:1');
	}
	// A closed panel removes the report features from the map.
	await page.getByTestId('listing-panel').getByRole('button', { name: 'Close' }).click();
	await expect(page.getByTestId('listing-panel')).toHaveCount(0);
	await expect.poll(() => drawn(page, 'area-report-parcel-fill')).toEqual([]);
	await expect.poll(() => drawn(page, 'area-report-item-point')).toEqual([]);
	expectOnlyAllowedHosts(net, baseURL!);
});

test('parcel data and the drawer with the raw attributes', async ({ page, context, baseURL }) => {
	const { section } = await open(page, context, baseURL!, { current: report(), stored: report() });
	const parcel = section.getByTestId('parcel');
	await expect(parcel).toContainText('15-13-428-019-0000');
	await expect(parcel).toContainText('$351,800 (2026)');
	await expect(parcel).toContainText('$193,490');
	await expect(parcel).toContainText('0.9611% (district 13)');
	await expect(parcel).toContainText('R-1-5000 · Single-family residential');
	await expect(parcel).toContainText('1 & 44');
	// The taxing entities are information only. The page shows no sum of the rates.
	const entities = section.getByTestId('tax-entities');
	await entities.locator('summary').click();
	await expect(entities.locator('li')).toHaveText(['Salt Lake City School District · 0.4321%', 'Salt Lake County · 0.1394%']);
	await expect(section).not.toContainText('0.5715%');
	await section.getByTestId('parcel-documents').locator('summary').click();
	await expect(section.getByTestId('parcel-documents')).toContainText('10432-1234');

	const drawer = section.getByTestId('official-attributes');
	expect(await drawer.evaluate((el) => (el as HTMLDetailsElement).open)).toBe(false);
	await drawer.locator('summary', { hasText: 'All official attributes' }).click();
	await expect(drawer.locator('h5')).toHaveText([/Salt Lake County GIS\s+slco_parcels/, /Salt Lake County GIS\s+slco_zones/]);
	await expect(drawer.getByTestId('attribute-row')).toHaveCount(3);
	const first = drawer.getByTestId('attribute-row').first();
	await expect(first.locator('dt')).toHaveText(['parcel_id', 'total_mkt_value', 'note', 'empty']);
	await expect(first.locator('dd')).toHaveText(['15134280190000', '351800', '<img src=x onerror=alert(1)>', '—']);
	// A value is text. It never becomes an element.
	await expect(drawer.locator('img')).toHaveCount(0);
	await noHorizontalScroll(page);
});

test('status line: "Waiting for tomorrow" for queued_next_day, and no poll', async ({ page, context, baseURL }) => {
	const waiting = report({ report_id: 60, state: 'queued_next_day', parts: ['house_permit'], finished_at: null, sources: [], items: [], summary: null });
	const { rec, section } = await open(page, context, baseURL!, { current: waiting, stored: null });
	await expect(section.getByTestId('area-report-status')).toHaveText('Waiting for tomorrow (daily limit)');
	// An open report stops a second request.
	await expect(section.getByTestId('area-report-button')).toBeDisabled();
	await expect(section.getByTestId('band')).toHaveCount(0);
	await page.waitForTimeout(3500);
	expect(rec.gets).toBe(1);
	expect(rec.paths.some((p) => p.endsWith('/features') || p.endsWith('/detail'))).toBe(false);
});

test('button: check boxes and radius go to the request, then the status line follows the report', async ({ page, context, baseURL }) => {
	const queued = report({ report_id: 51, state: 'queued', finished_at: null, sources: [], items: [], summary: null });
	const world: World = { current: null, stored: null, after: { current: queued, stored: null } };
	const { rec, section } = await open(page, context, baseURL!, world);
	await expect(section.getByTestId('area-report-status')).toHaveText('No report');
	const button = section.getByTestId('area-report-button');
	await expect(button).toHaveText('Get area report');
	await expect(button).toHaveAttribute('title', '17 of 20 reports left today.');
	for (const name of ['Permits on this house', 'Activity nearby', 'Parcel data (official GIS)']) {
		await expect(section.getByLabel(name)).toBeChecked();
	}
	await expect(section.getByLabel('Radius')).toHaveValue('1');
	await section.getByLabel('Parcel data (official GIS)').uncheck();
	await section.getByLabel('Radius').selectOption('0.5');
	await button.click();
	await expect(section.getByTestId('area-report-status')).toHaveText('Requested');
	expect(rec.posts).toHaveLength(1);
	expect(rec.posts[0].body).toEqual({ parts: ['house_permit', 'activity', 'plan'], radius_mi: 0.5, refresh: false });
	expect(rec.posts[0].csrf).not.toBeNull();
	// The page asks again while the report is open. The finished report then shows.
	world.current = report({ report_id: 51, state: 'running', finished_at: null, sources: [], items: [], summary: null });
	await expect(section.getByTestId('area-report-status')).toHaveText('Running');
	const done = report({ report_id: 51, state: 'done', sources: [report().sources[0]], summary: { long_range_after_year: 2031 } });
	world.current = done;
	world.stored = done;
	await expect(section.getByTestId('area-report-status')).toHaveText(/^Done 2026-11-14 \d\d:42$/);
	await expect(section.getByTestId('band')).toHaveCount(3);
	const gets = rec.gets;
	await page.waitForTimeout(3500);
	expect(rec.gets).toBe(gets);
});

test('refused request: the limit text shows and the stored report stays', async ({ page, context, baseURL }) => {
	const world: World = {
		current: report({ state: 'done' }),
		stored: report({ state: 'done' }),
		post: { status: 429, body: { created: true, report: null, limits: LIMITS, detail: 'This listing had a refresh in the last 24 hours. Try again later.' } }
	};
	const { rec, section } = await open(page, context, baseURL!, world);
	await expect(section.getByTestId('area-report-status')).toHaveText(/^Done 2026-11-14 \d\d:42$/);
	await section.getByTestId('area-report-button').click();
	await expect(section.getByRole('alert')).toHaveText('This listing had a refresh in the last 24 hours. Try again later.');
	expect(rec.posts[0].body).toEqual({ parts: ['house_permit', 'activity', 'plan', 'parcel'], radius_mi: 1, refresh: true });
	await expect(section.getByTestId('band')).toHaveCount(3);
});

test('limits: the refresh wait and the daily limit disable the button with a reason', async ({ page, context, baseURL }) => {
	const next = new Date(Date.now() + 3 * 3600_000).toISOString();
	const world: World = { current: report({ state: 'done' }), stored: report({ state: 'done' }), limits: { ...LIMITS, refresh_available_at: next } };
	const { section } = await open(page, context, baseURL!, world);
	const button = section.getByTestId('area-report-button');
	await expect(button).toHaveText('Refresh');
	await expect(button).toBeDisabled();
	await expect(button).toHaveAttribute('title', /^One refresh in 24 hours for each listing\. Next refresh: /);
});

test('cover: an older wide report shows after a narrow refresh, and a different choice is no refresh', async ({ page, context, baseURL }) => {
	// Sequence of the review finding: full report with 1 mi (50), refresh with 0.25 mi (52), request with 1 mi.
	const wide = report({ state: 'done' });
	const narrow = report({ report_id: 52, state: 'done', trigger: 'refresh', radius_m: 402, radius_mi: 0.25, requested_at: '2026-11-15T09:00:00Z', finished_at: '2026-11-15T09:01:00Z', items: ITEMS.slice(0, 2), item_total: 2 });
	const next = new Date(Date.now() + 20 * 3600_000).toISOString();
	const limits = { ...LIMITS, refresh_available_at: next };
	const world: World = {
		current: narrow,
		stored: narrow,
		limits,
		byId: { '50': wide },
		post: { status: 200, body: { created: false, report: { ...wide, items: [], item_total: 0 }, limits } }
	};
	const { rec, section } = await open(page, context, baseURL!, world);
	const button = section.getByTestId('area-report-button');
	const counts = section.getByTestId('band').locator('h5');
	await expect(counts).toHaveText([/\(2\)$/, /\(0\)$/, /\(0\)$/]);
	// The stored report has 0.25 mi. The choice of 1 mi is a normal request. The refresh limit does not stop it.
	await expect(section.getByLabel('Radius')).toHaveValue('1');
	await expect(button).toHaveText('Get area report');
	await expect(button).toBeEnabled();
	// The same choice as the stored report is a refresh. The refresh of 24 hours is used.
	await section.getByLabel('Radius').selectOption('0.25');
	await expect(button).toHaveText('Refresh');
	await expect(button).toBeDisabled();
	await section.getByLabel('Radius').selectOption('1');
	await button.click();
	// The server created no report. The panel shows the wide report of the answer.
	await expect(counts).toHaveText([/\(2\)$/, /\(1\)$/, /\(1\)$/]);
	await expect(section.getByTestId('band').nth(2)).toContainText('Rezone petition');
	await expect(section).toContainText('Stored report:');
	expect(rec.posts).toHaveLength(1);
	expect(rec.posts[0].body).toEqual({ parts: ['house_permit', 'activity', 'plan', 'parcel'], radius_mi: 1, refresh: false });
	expect(rec.storedIds).toEqual([null, '50']);
	await expect.poll(() => rec.paths).toContain('GET /api/listings/1/area-report/50/detail');
	expect(rec.paths).toContain('GET /api/listings/1/area-report/50/features');
	// The shown report now has the choice. The button is a refresh again.
	await expect(button).toHaveText('Refresh');
	// A narrow choice with a wide stored report is a normal request, not a refresh.
	await section.getByLabel('Radius').selectOption('0.5');
	await expect(button).toHaveText('Get area report');
	await expect(button).toBeEnabled();
});
