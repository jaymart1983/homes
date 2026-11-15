// P0-07 map checks: E-7 policy, basemap fallback with fonts and sprites, failover, WebGL recovery, layers.
import { expect, test } from '@playwright/test';
import { cspViolations, expectOnlyAllowedHosts, guardNetwork, mockApi, recordCsp, rendered, waitForMap } from './helpers';

const SLC: [number, number] = [-111.891, 40.761];

test.beforeEach(async ({ page }) => {
	await recordCsp(page);
});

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
	expect(await rendered(page, ['listings-points', 'listings-clusters'])).toBeGreaterThan(0);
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
	await page.evaluate((c) => {
		const m = (window as unknown as { __scoutMap: { map: { jumpTo(o: unknown): void } } }).__scoutMap.map;
		m.jumpTo({ center: c, zoom: 6 });
	}, SLC);
	await waitForMap(page, 'local');
	expect(await rendered(page, ['earth'])).toBeGreaterThan(0);
	expect(await rendered(page, ['water'])).toBeGreaterThan(0);
	expect(await rendered(page, ['roads_highway'])).toBeGreaterThan(0);
	// The town label needs the glyphs. The town icon needs the sprite sheet.
	// The listing cluster label hides the town label by collision. Hide the listing layer first.
	await page.getByRole('button', { name: /Listings/ }).click();
	await expect.poll(() => rendered(page, ['places_locality'])).toBeGreaterThan(0);
	const hasIcon = await page.evaluate(() => {
		const m = (window as unknown as { __scoutMap: { map: { hasImage(id: string): boolean } } }).__scoutMap.map;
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
	expect(await rendered(page, ['listings-points', 'listings-clusters'])).toBeGreaterThan(0);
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
	const nav = page.getByRole('navigation', { name: 'Main' });
	await nav.getByRole('link', { name: 'Plan' }).click();
	await expect(page).toHaveURL(/\/plan$/);
	await nav.getByRole('link', { name: 'Map' }).click();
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
	const nav = page.getByRole('navigation', { name: 'Main' });
	await nav.getByRole('link', { name: 'Plan' }).click();
	await expect(page).toHaveURL(/\/plan$/);
	await nav.getByRole('link', { name: 'Map' }).click();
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
	expect(await rendered(page, ['listings-points', 'listings-clusters'])).toBeGreaterThan(0);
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
	expect(await rendered(page, ['listings-points', 'listings-clusters'])).toBeGreaterThan(0);
	expect(await page.locator('canvas.maplibregl-canvas').count()).toBe(1);
});

test('listing layer: out-of-band rows hidden, legacy note, panel with tap-only links, no photo', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	await expect(page.getByTestId('legacy-banner')).toHaveText('Listings: data from before 2026-11-03');
	await expect(page.getByRole('button', { name: /Listings \(2\)/ })).toBeVisible();
	const ids = await page.evaluate(() => {
		const m = (window as unknown as { __scoutMap: { map: { querySourceFeatures(s: string): { id?: number; properties: { cluster?: boolean } }[] } } }).__scoutMap.map;
		return m.querySourceFeatures('listings').filter((f) => !f.properties.cluster).map((f) => f.id);
	});
	expect(ids).not.toContain(2);
	// Zoom in so that each listing is one point, then open listing 1.
	await page.evaluate(() => {
		const m = (window as unknown as { __scoutMap: { map: { jumpTo(o: unknown): void } } }).__scoutMap.map;
		m.jumpTo({ center: [-111.88, 40.76], zoom: 15 });
	});
	await waitForMap(page, 'openfreemap');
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
	// CH-9 adds app-internal links to Plan notes in the panel.
	const links = panel.locator('a');
	expect(await links.count()).toBeGreaterThan(0);
	for (const a of await links.all()) {
		const href = (await a.getAttribute('href')) ?? '';
		if (href.startsWith('/') && !href.startsWith('//')) continue;
		expect(await a.getAttribute('target')).toBe('_blank');
		expect(await a.getAttribute('rel')).toBe('noopener noreferrer');
	}
});

test('layer chips hide and show the campground layer', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	expect(await rendered(page, ['campgrounds-points'])).toBeGreaterThan(0);
	await page.getByRole('button', { name: /Campgrounds/ }).click();
	await expect.poll(() => rendered(page, ['campgrounds-points'])).toBe(0);
	await page.getByRole('button', { name: /Campgrounds/ }).click();
	await expect.poll(() => rendered(page, ['campgrounds-points'])).toBeGreaterThan(0);
});
