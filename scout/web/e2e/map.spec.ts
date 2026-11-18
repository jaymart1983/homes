// P0-07 map checks: E-7 policy, basemap fallback with fonts and sprites, failover, WebGL recovery, layers.
// S5 (AiR rebuild): Zillow-style markers (no clusters, dots, price pills), the layer pills, the pill bar order
// and the AiR map scope.
import { expect, test, type Page } from '@playwright/test';
import { cspViolations, expectOnlyAllowedHosts, guardNetwork, mockApi, noHorizontalScroll, recordCsp, rendered, waitForMap } from './helpers';

const SLC: [number, number] = [-111.891, 40.761];
type MapHandle = {
	__scoutMap: {
		map: {
			jumpTo(o: unknown): void;
			getLayer(id: string): unknown;
			hasImage(id: string): boolean;
			getZoom(): number;
			queryRenderedFeatures(o: unknown): { properties: Record<string, unknown> }[];
		};
	};
};

test.beforeEach(async ({ page }) => {
	await recordCsp(page);
	await page.addInitScript(() => {
		try {
			sessionStorage.removeItem('scout.camera');
		} catch {
			// The test then starts with the stored camera.
		}
	});
});

async function jump(page: Page, center: [number, number], zoom: number, kind = 'openfreemap') {
	await page.evaluate(([c, z]) => (window as unknown as MapHandle).__scoutMap.map.jumpTo({ center: c, zoom: z }), [center, zoom] as const);
	await waitForMap(page, kind);
}

function layerProps(page: Page, layer: string) {
	return page.evaluate((id) => (window as unknown as MapHandle).__scoutMap.map.queryRenderedFeatures({ layers: [id] }).map((f) => f.properties), layer);
}

/** The Listings pill opens the listing filters. "Hide layer" turns the listing layer off. */
async function hideListings(page: Page) {
	await page.locator('[data-pill="listings"]').click();
	await page.getByTestId('filter-sheet').getByTestId('hide-layer').click();
	await expect(page.locator('[data-pill="listings"]')).toHaveCount(0);
}

/** Leave the map with a client navigation and come back. The module state of the app stays. */
async function leaveAndReturn(page: Page) {
	await page.evaluate(() => {
		const a = document.createElement('a');
		a.href = '/feed';
		a.textContent = 'away';
		a.id = 'e2e-away';
		document.body.append(a);
	});
	// The shell can cover the link. A script click is enough for the client router.
	await page.locator('#e2e-away').evaluate((a) => (a as HTMLAnchorElement).click());
	await expect(page).toHaveURL(/\/feed$/);
	await page.goBack();
	await expect(page).toHaveURL(/\/$/);
}

test('the page has the exact E-7 image policy and no inline script', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	const res = await page.goto('/');
	const csp = res!.headers()['content-security-policy'];
	expect(csp).toContain("img-src 'self' https://img.scoutguide.net data: blob:");
	expect(csp).toContain("script-src 'self'");
	expect(await page.locator('script:not([src])').count()).toBe(0);
	await waitForMap(page);
	// E-7: an image on a .invalid host is blocked.
	await page.evaluate(() => {
		const img = document.createElement('img');
		img.src = 'https://photo.test.invalid/x.jpg';
		document.body.append(img);
	});
	await expect.poll(() => cspViolations(page)).toContainEqual(expect.stringContaining('photo.test.invalid'));
	await page.evaluate(() => document.querySelectorAll('img').forEach((i) => i.remove()));
});

test('the map loads under the policy with OpenFreeMap', async ({ page, context, baseURL }) => {
	await mockApi(context);
	const net = await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	expect(await rendered(page, ['water', 'highway'])).toBeGreaterThan(0);
	expect(await rendered(page, ['listings-dots'])).toBeGreaterThan(0);
	expect(await rendered(page, ['campgrounds-points'])).toBeGreaterThan(0);
	await expect(page.getByTestId('basemap-notice')).toHaveCount(0);
	expect(await cspViolations(page)).toEqual([]);
	expectOnlyAllowedHosts(net, baseURL!);
	expect(net.ofm).toContain('/styles/liberty');
});

test('with OpenFreeMap blocked, the fallback style draws the local file with fonts and sprites', async ({
	page,
	context,
	baseURL
}) => {
	await mockApi(context);
	const net = await guardNetwork(context, baseURL!, 'block');
	const fonts: { url: string; status: number }[] = [];
	const sprites: { url: string; status: number }[] = [];
	page.on('response', (r) => {
		const p = new URL(r.url()).pathname;
		if (p.startsWith('/map/fonts/')) fonts.push({ url: p, status: r.status() });
		if (p.startsWith('/map/sprites/')) sprites.push({ url: p, status: r.status() });
	});
	await page.goto('/');
	await waitForMap(page, 'local');
	await expect(page.getByTestId('basemap-notice')).toContainText('local basemap file');
	await jump(page, SLC, 6, 'local');
	expect(await rendered(page, ['earth'])).toBeGreaterThan(0);
	expect(await rendered(page, ['water'])).toBeGreaterThan(0);
	expect(await rendered(page, ['roads_highway'])).toBeGreaterThan(0);
	// The town label needs the glyphs. The town icon needs the sprite sheet. Hide the listing layer first.
	await hideListings(page);
	await expect.poll(() => rendered(page, ['places_locality'])).toBeGreaterThan(0);
	const hasIcon = await page.evaluate(() => {
		const m = (window as unknown as MapHandle).__scoutMap.map;
		return m.hasImage('capital') || m.hasImage('townspot');
	});
	expect(hasIcon).toBe(true);
	expect(fonts.length).toBeGreaterThan(0);
	expect(fonts.every((f) => f.status === 200)).toBe(true);
	expect(sprites.some((s) => s.url.endsWith('.json') && s.status === 200)).toBe(true);
	expect(sprites.some((s) => s.url.endsWith('.png') && s.status === 200)).toBe(true);
	expect(await cspViolations(page)).toEqual([]);
	expectOnlyAllowedHosts(net, baseURL!);
	// Only the blocked style request went to OpenFreeMap. The fallback uses the app origin only.
	expect(net.ofm.every((p) => p === '/styles/liberty')).toBe(true);
});

test('the map changes to the local file when OpenFreeMap tiles fail during use', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'tiles-fail');
	await page.goto('/');
	await page.waitForFunction(() => (window as unknown as { __scoutMap?: { stats: { failovers: number } } }).__scoutMap?.stats.failovers === 1, null, {
		timeout: 30_000
	});
	await waitForMap(page, 'local');
	await expect(page.getByTestId('basemap-notice')).toContainText('changed to the local basemap file');
	expect(await rendered(page, ['earth'])).toBeGreaterThan(0);
	expect(await rendered(page, ['listings-dots'])).toBeGreaterThan(0);
});

/** Answer the first request for the local file with 503. Send each later request to the server. */
async function failFirstLocalFileRequest(context: import('@playwright/test').BrowserContext) {
	const seen = { count: 0 };
	await context.route('**/tiles/ut_id.pmtiles', (r) => {
		seen.count++;
		if (seen.count === 1) return r.fulfill({ status: 503, body: '{"detail":"Try again later."}' });
		return r.fallback();
	});
	return seen;
}

test('one failed check of the local file does not block the start choice later', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'block');
	const seen = await failFirstLocalFileRequest(context);
	await page.goto('/');
	await waitForMap(page, 'none');
	expect(seen.count).toBe(1);
	// A client navigation keeps the module state. The map must check the file again.
	await leaveAndReturn(page);
	await waitForMap(page, 'local');
	expect(seen.count).toBeGreaterThan(1);
	expect(await rendered(page, ['earth'])).toBeGreaterThan(0);
});

test('one failed check of the local file does not block a later failover', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'tiles-fail');
	const seen = await failFirstLocalFileRequest(context);
	await page.goto('/');
	// The first failover checks the local file and gets 503. The map keeps OpenFreeMap.
	await expect.poll(() => seen.count, { timeout: 30_000 }).toBe(1);
	const first = await page.evaluate(() => {
		const s = (window as unknown as { __scoutMap: { kind: string | null; stats: { failovers: number } } }).__scoutMap;
		return { kind: s.kind, failovers: s.stats.failovers };
	});
	expect(first.kind).toBe('openfreemap');
	expect(first.failovers).toBe(0);
	// A new map in the same page session fails over again. This time the file answers.
	await leaveAndReturn(page);
	await page.waitForFunction(() => (window as unknown as { __scoutMap?: { stats: { failovers: number } } }).__scoutMap?.stats.failovers === 1, null, {
		timeout: 30_000
	});
	await waitForMap(page, 'local');
	await expect(page.getByTestId('basemap-notice')).toContainText('changed to the local basemap file');
	expect(await rendered(page, ['earth'])).toBeGreaterThan(0);
});

test('with no basemap source, the overlays still work', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'block');
	await context.route('**/tiles/ut_id.pmtiles', (r) => r.fulfill({ status: 404, body: '{"detail":"The basemap file does not exist."}' }));
	await page.goto('/');
	await waitForMap(page, 'none');
	await expect(page.getByTestId('basemap-notice')).toContainText('No basemap');
	expect(await rendered(page, ['listings-dots'])).toBeGreaterThan(0);
});

test('the map recovers after a lost WebGL context', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'block');
	await page.goto('/');
	await waitForMap(page, 'local');
	const lost = await page.evaluate(() => {
		const m = (window as unknown as { __scoutMap: { map: { getCanvas(): HTMLCanvasElement } } }).__scoutMap.map;
		const gl = m.getCanvas().getContext('webgl2');
		const ext = gl?.getExtension('WEBGL_lose_context');
		if (!ext) return false;
		ext.loseContext();
		// Some browsers never restore the context. The app must not depend on the restore event.
		return true;
	});
	expect(lost).toBe(true);
	await page.waitForFunction(() => (window as unknown as { __scoutMap: { stats: { rebuilds: number } } }).__scoutMap.stats.rebuilds >= 1, null, {
		timeout: 15_000
	});
	await waitForMap(page, 'local');
	const fresh = await page.evaluate(() => {
		const m = (window as unknown as { __scoutMap: { map: { getCanvas(): HTMLCanvasElement } } }).__scoutMap.map;
		return !m.getCanvas().getContext('webgl2')?.isContextLost();
	});
	expect(fresh).toBe(true);
	expect(await rendered(page, ['earth'])).toBeGreaterThan(0);
	expect(await rendered(page, ['listings-dots'])).toBeGreaterThan(0);
	expect(await page.locator('canvas.maplibregl-canvas').count()).toBe(1);
});

test('listing layer: out-of-band rows hidden, no map notes, panel with legacy note and tap-only links, no photo', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	// The map shows no legacy-data or hidden-listings note (owner, 2026-11-17). The panel keeps the legacy note.
	await expect(page.getByTestId('legacy-banner')).toHaveCount(0);
	await expect(page.getByTestId('hidden-note')).toHaveCount(0);
	await expect(page.locator('[data-pill="listings"]')).toHaveText('Listings (2)');
	const ids = await page.evaluate(() => {
		const m = (window as unknown as { __scoutMap: { map: { querySourceFeatures(s: string): { id?: number }[] } } }).__scoutMap.map;
		return m.querySourceFeatures('listings').map((f) => f.id);
	});
	expect(ids).not.toContain(2);
	// Zoom in, then open listing 1.
	await jump(page, [-111.88, 40.76], 15);
	const box = await page.getByTestId('map').boundingBox();
	const point = await page.evaluate(() => {
		const m = (window as unknown as { __scoutMap: { map: { project(c: [number, number]): { x: number; y: number } } } }).__scoutMap.map;
		return m.project([-111.88, 40.76]);
	});
	await page.mouse.click(box!.x + point.x, box!.y + point.y);
	const panel = page.getByTestId('listing-panel');
	await expect(panel).toContainText('$450,000');
	await expect(panel.getByTestId('legacy-note')).toHaveText('data from before 2026-11-03');
	expect(await page.locator('img').count()).toBe(0);
	// Phase 1 (UI-01, owner decision): outside links open only on a tap, in a new tab, with no referrer.
	const links = panel.locator('a');
	expect(await links.count()).toBeGreaterThan(0);
	for (const a of await links.all()) {
		const href = (await a.getAttribute('href')) ?? '';
		if (href.startsWith('/') && !href.startsWith('//')) continue;
		expect(await a.getAttribute('target')).toBe('_blank');
		expect(await a.getAttribute('rel')).toBe('noopener noreferrer');
	}
});

test('markers: no cluster layer, dots with no price zoomed out, price pills from zoom 11.5', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	const layer = (id: string) => page.evaluate((i) => (window as unknown as MapHandle).__scoutMap.map.getLayer(i) !== undefined, id);
	expect(await layer('listings-clusters')).toBe(false);
	expect(await layer('listings-cluster-count')).toBe(false);
	// Zoomed out: each listing is a dot. No dot has a number or a price.
	await jump(page, [-111.8, 40.68], 9);
	expect((await layerProps(page, 'listings-dots')).map((p) => p.id).sort()).toEqual([1, 3]);
	expect(await rendered(page, ['listings-price', 'listings-stack-count'])).toBe(0);
	await jump(page, [-111.88, 40.76], 11.4);
	expect(await rendered(page, ['listings-price'])).toBe(0);
	// Zoomed in: the price pill marks the point. The map draws each pill image when a layer asks for it.
	await jump(page, [-111.88, 40.76], 12);
	await expect.poll(async () => (await layerProps(page, 'listings-price')).map((p) => p.price_label)).toEqual(['450K']);
	const pill = (await layerProps(page, 'listings-price'))[0].pill as string;
	expect(await page.evaluate((id) => (window as unknown as MapHandle).__scoutMap.map.hasImage(id), pill)).toBe(true);
	expect((await layerProps(page, 'listings-dots')).map((p) => p.id)).toContain(1);
});

test('pills follow Layers, a pill opens its filters, no Plan notes chip', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	const bar = page.getByTestId('pill-bar');
	await expect(bar.locator('[data-pill]')).toHaveText(['Listings (2)', 'Campgrounds (1)']);
	await expect(page.getByTestId('chip-plan-notes')).toHaveCount(0);
	await expect(page.getByText(/Plan notes/)).toHaveCount(0);
	await expect(page.getByTestId('filters-chip')).toHaveCount(0);
	// The Layers pill is first, left of the layer pills.
	await expect(bar.locator('button').first()).toHaveAttribute('data-testid', 'layers-chip');
	// Layers turns the campground layer off: its pill goes away.
	await page.getByTestId('layers-chip').click();
	const sheet = page.getByTestId('layer-sheet');
	await sheet.locator('[data-layer="campgrounds"]').click();
	await expect(bar.locator('[data-pill]')).toHaveText(['Listings (2)']);
	await expect.poll(() => rendered(page, ['campgrounds-points'])).toBe(0);
	await sheet.locator('[data-layer="campgrounds"]').click();
	await expect(bar.locator('[data-pill]')).toHaveText(['Listings (2)', 'Campgrounds (1)']);
	await expect.poll(() => rendered(page, ['campgrounds-points'])).toBeGreaterThan(0);
	// A press on the map outside the sheet closes it. On a phone the sheet and the AiR sheet cover much of the
	// map, so find a point where the map canvas is on top.
	const free = await page.evaluate(() => {
		const r = document.querySelector('canvas.maplibregl-canvas')!.getBoundingClientRect();
		for (let y = r.bottom - 20; y > r.top + 20; y -= 10) {
			const x = r.right - 60;
			if (document.elementFromPoint(x, y)?.tagName === 'CANVAS') return { x, y };
		}
		return null;
	});
	expect(free).not.toBeNull();
	await page.mouse.click(free!.x, free!.y);
	await expect(sheet).toHaveCount(0);
	// The Listings pill opens the listing filters. Escape closes them.
	await page.locator('[data-pill="listings"]').click();
	await expect(page.getByTestId('filter-sheet')).toBeVisible();
	await page.keyboard.press('Escape');
	await expect(page.getByTestId('filter-sheet')).toHaveCount(0);
	// The Campgrounds pill opens its popover. "Hide layer" turns the layer off.
	await page.locator('[data-pill="campgrounds"]').click();
	const pop = page.getByTestId('layer-popover');
	await expect(pop).toHaveAttribute('data-layer', 'campgrounds');
	await pop.getByTestId('hide-layer').click();
	await expect(pop).toHaveCount(0);
	await expect(page.locator('[data-pill="campgrounds"]')).toHaveCount(0);
	await expect.poll(() => rendered(page, ['campgrounds-points'])).toBe(0);
});

test('the bar has Profile, Drive, Areas and Layers at the left, and Filter just left of the search', async ({ page, context, baseURL }) => {
	test.skip(test.info().project.name === 'phone-375', 'A phone has two rows. The phone test covers them.');
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	const box = async (id: string) => (await page.getByTestId(id).boundingBox())!;
	const profile = await box('profile-button');
	const drive = await box('drive-chip');
	const areas = await box('saved-areas');
	const layers = await box('layers-chip');
	const filter = await box('filter-button');
	const search = (await page.getByRole('combobox', { name: 'Search the map and Files' }).boundingBox())!;
	expect(profile.x + profile.width).toBeLessThanOrEqual(drive.x);
	expect(drive.x + drive.width).toBeLessThanOrEqual(areas.x);
	expect(areas.x + areas.width).toBeLessThanOrEqual(layers.x);
	expect(layers.x + layers.width).toBeLessThanOrEqual(filter.x);
	expect(filter.x + filter.width).toBeLessThanOrEqual(search.x);
	expect(search.x - (filter.x + filter.width)).toBeLessThan(16);
	for (const b of [drive, areas, layers, filter]) expect(Math.abs(b.y - drive.y)).toBeLessThan(4);
	// No Utah or Boise segment.
	await expect(page.getByRole('group', { name: 'Region' })).toHaveCount(0);
});

test('one Filter panel holds the listing filters and the Files filter, with a count badge', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	await expect(page.getByTestId('filter-count')).toHaveCount(0);
	await page.getByTestId('filter-button').click();
	const sheet = page.getByTestId('filter-sheet');
	await expect(sheet.getByRole('heading', { name: 'Listings' })).toBeVisible();
	await expect(sheet.getByTestId('files-filter-head')).toHaveText('Files');
	await sheet.getByRole('radio', { name: 'Visited', exact: true }).click();
	await sheet.getByTestId('files-sort').selectOption('todo');
	await expect(page.getByTestId('filter-count')).toHaveText('2');
	await sheet.getByRole('radio', { name: 'All', exact: true }).click();
	await expect(page.getByTestId('filter-count')).toHaveText('1');
});

test('on a 375 px phone the bar fits and the layer row scrolls sideways', async ({ page, context, baseURL }) => {
	await page.setViewportSize({ width: 375, height: 812 });
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	await noHorizontalScroll(page);
	for (const id of ['drive-chip', 'saved-areas', 'layers-chip']) {
		const b = await page.getByTestId(id).boundingBox();
		expect(b!.x).toBeGreaterThanOrEqual(0);
		expect(b!.height).toBeGreaterThanOrEqual(40);
	}
	// The Saved Areas label is not cut.
	expect(await page.getByTestId('saved-areas').locator('.label').evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
	const search = await page.getByRole('combobox', { name: 'Search the map and Files' }).boundingBox();
	expect(search!.x + search!.width).toBeLessThanOrEqual(375);
	expect(search!.width).toBeGreaterThan(100);
	const bar = await page.getByTestId('layer-row').evaluate((el) => ({ wrap: getComputedStyle(el).flexWrap, overflow: getComputedStyle(el).overflowX }));
	expect(bar).toEqual({ wrap: 'nowrap', overflow: 'auto' });
	// The Listings filter sheet and the Saved Areas menu fit the screen.
	await page.getByTestId('saved-areas').click();
	const menu = await page.getByTestId('saved-areas-menu').boundingBox();
	expect(menu!.x + menu!.width).toBeLessThanOrEqual(375);
	await noHorizontalScroll(page);
});

test('the AiR map scope updates on pan', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	type Scope = { mode: string; bounds: number[] | null; visible_listing_ids: number[]; visible_listing_total: number; layers: string[] };
	const scope = () => page.evaluate(() => (window as unknown as { __scoutScope: { snapshot(): Scope } }).__scoutScope.snapshot());
	await expect.poll(async () => (await scope()).bounds !== null).toBe(true);
	const start = await scope();
	expect(start.mode).toBe('view');
	expect(start.layers).toEqual(['listings', 'campgrounds']);
	expect(start.visible_listing_ids.sort()).toEqual([1, 3]);
	// Pan to listing 1 only.
	await jump(page, [-111.88, 40.76], 15);
	await expect.poll(async () => (await scope()).visible_listing_ids).toEqual([1]);
	const after = await scope();
	expect(after.bounds).not.toEqual(start.bounds);
	expect(after.visible_listing_total).toBe(1);
	// The camera of this tab is in sessionStorage.
	const cam = await page.evaluate(() => JSON.parse(sessionStorage.getItem('scout.camera') ?? 'null'));
	expect(cam.zoom).toBe(15);
});
