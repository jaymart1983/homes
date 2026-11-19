// S5 Saved Areas (AIR-PLAN section 4, "S5 Map"): save the view, select, zoom, rename, delete, draw.
// The tests answer /api/saved-areas with an in-memory list. No request leaves the test server.
import { expect, test, type BrowserContext, type Page } from '@playwright/test';
import { areasButton, expectOnlyAllowedHosts, guardNetwork, mockApi, noHorizontalScroll, recordCsp, rendered, waitForMap } from './helpers';

type Area = { id: number; name: string; bounds: number[]; geometry: { type: string; coordinates: number[][][] }; source: string; listing_count: number; created_by: number | null; coverage?: unknown };
type Call = { method: string; path: string; body: Record<string, unknown> | null; csrf: string | null };

function box(id: number, name: string, b: number[], source = 'seed'): Area {
	const [w, s, e, n] = b;
	return {
		id,
		name,
		bounds: b,
		geometry: {
			type: 'Polygon',
			coordinates: [
				[
					[w, s],
					[e, s],
					[e, n],
					[w, n],
					[w, s]
				]
			]
		},
		source,
		listing_count: 0,
		created_by: null
	};
}

async function mockAreas(context: BrowserContext) {
	const state = {
		areas: [box(1, 'Utah', [-112.6, 40.28, -111.18, 40.96]), box(2, 'Boise', [-116.68, 43.4, -115.8, 43.8])],
		next: 3,
		calls: [] as Call[]
	};
	await context.route(/\/api\/saved-areas/, async (route) => {
		const req = route.request();
		const path = new URL(req.url()).pathname;
		const method = req.method();
		const body = req.postData() ? (JSON.parse(req.postData()!) as Record<string, unknown>) : null;
		state.calls.push({ method, path, body, csrf: req.headers()['x-csrf-token'] ?? null });
		const json = (status: number, b?: unknown) => route.fulfill({ status, contentType: 'application/json', body: b === undefined ? '' : JSON.stringify(b) });
		if (path === '/api/saved-areas' && method === 'GET') return json(200, { areas: state.areas });
		if (path === '/api/saved-areas' && method === 'POST') {
			const name = String(body!.name);
			if (state.areas.some((a) => a.name.toLowerCase() === name.toLowerCase())) return json(409, { detail: `An area with the name "${name}" exists.` });
			let area: Area;
			if (body!.bounds) area = box(state.next++, name, body!.bounds as number[], 'bounds');
			else {
				const g = body!.geometry as Area['geometry'];
				const pts = g.coordinates[0];
				const xs = pts.map((p) => p[0]);
				const ys = pts.map((p) => p[1]);
				area = { ...box(state.next++, name, [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)], 'drawn'), geometry: g };
			}
			area.created_by = 1;
			state.areas.push(area);
			return json(201, area);
		}
		const m = /^\/api\/saved-areas\/(\d+)$/.exec(path);
		const area = m ? state.areas.find((a) => a.id === Number(m[1])) : undefined;
		if (!area) return json(404, { detail: 'The saved area does not exist.' });
		if (method === 'PATCH') {
			area.name = String(body!.name);
			return json(200, area);
		}
		if (method === 'DELETE') {
			state.areas = state.areas.filter((a) => a.id !== area.id);
			return route.fulfill({ status: 204 });
		}
		return json(405, { detail: 'No mock.' });
	});
	return state;
}

function center(page: Page) {
	return page.evaluate(() => {
		const c = (window as unknown as { __scoutMap: { map: { getCenter(): { lng: number; lat: number } } } }).__scoutMap.map.getCenter();
		return [c.lng, c.lat];
	});
}

async function jump(page: Page, c: [number, number], zoom: number) {
	await page.evaluate(([cc, z]) => (window as unknown as { __scoutMap: { map: { jumpTo(o: unknown): void } } }).__scoutMap.map.jumpTo({ center: cc, zoom: z }), [c, zoom] as const);
	await waitForMap(page, 'openfreemap');
}

/** Owner, 2026-11-18: the server keeps the Saved Area of each person (/api/prefs). A reload reads it back. */
async function mockPrefs(ctx: BrowserContext): Promise<{ area: number | null }> {
	const state: { area: number | null } = { area: null };
	await ctx.route(/\/api\/prefs(\/.*)?$/, (route) => {
		const req = route.request();
		if (req.method() === 'PUT') {
			state.area = req.postDataJSON().value;
			return route.fulfill({ json: { key: 'map.saved_area', value: state.area } });
		}
		return route.fulfill({ json: { prefs: state.area === null ? {} : { 'map.saved_area': state.area } } });
	});
	return state;
}

test.beforeEach(async ({ page }) => {
	await recordCsp(page);
	await page.addInitScript(() => {
		try {
			if (!sessionStorage.getItem('s5-clean')) {
				localStorage.removeItem('scout.savedArea');
				sessionStorage.removeItem('scout.camera');
				sessionStorage.setItem('s5-clean', '1');
			}
		} catch {
			// The test then starts with the stored choice.
		}
	});
});

test('save the view, select it, zoom to it, rename it, delete it', async ({ page, context, baseURL }) => {
	await mockApi(context);
	const net = await guardNetwork(context, baseURL!, 'mock');
	const rec = await mockAreas(context);
	const prefs = await mockPrefs(context);
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	await areasButton(page);
	await expect(await areasButton(page)).toHaveText(/All areas/);
	await (await areasButton(page)).click();
	const menu = page.getByTestId('saved-areas-menu');
	// The old quick views are saved areas.
	await expect(menu.locator('li.item')).toHaveCount(2);
	await expect(menu.locator('li.item').first()).toContainText('Utah');

	// A click on an area zooms there and selects it.
	await menu.getByRole('button', { name: /^Boise/ }).click();
	await expect(menu).toHaveCount(0);
	await expect(await areasButton(page)).toHaveText(/Boise/);
	await expect.poll(async () => (await center(page))[0]).toBeLessThan(-116);
	await waitForMap(page, 'openfreemap');
	await expect.poll(() => rendered(page, ['saved-area-line'])).toBeGreaterThan(0);
	await expect.poll(() => prefs.area).toBe(2);

	// Save the current view with a name.
	await jump(page, [-111.88, 40.76], 13);
	await (await areasButton(page)).click();
	await menu.getByRole('button', { name: 'Save current view…' }).click();
	await menu.getByLabel('Name this view').fill('Downtown SLC');
	await menu.getByRole('button', { name: 'Save', exact: true }).click();
	await expect(await areasButton(page)).toHaveText(/Downtown SLC/);
	const post = rec.calls.find((c) => c.method === 'POST' && c.path === '/api/saved-areas')!;
	expect(post.csrf).not.toBeNull();
	expect(post.body!.name).toBe('Downtown SLC');
	const [w, s, e, n] = post.body!.bounds as number[];
	expect(w < -111.88 && -111.88 < e && s < 40.76 && 40.76 < n).toBe(true);
	await expect.poll(() => prefs.area).toBe(3);
	// The selection is the AiR scope.
	const scope = await page.evaluate(() => (window as unknown as { __scoutScope: { snapshot(): { mode: string; saved_area_id: number | null; saved_area_name: string | null } } }).__scoutScope.snapshot());
	expect(scope).toMatchObject({ mode: 'saved_area', saved_area_id: 3, saved_area_name: 'Downtown SLC' });

	// A duplicate name shows an error and sends no request.
	await (await areasButton(page)).click();
	await menu.getByRole('button', { name: 'Save current view…' }).click();
	await menu.getByLabel('Name this view').fill('downtown slc');
	await menu.getByRole('button', { name: 'Save', exact: true }).click();
	await expect(menu.getByRole('alert')).toHaveText('This name is in use.');
	expect(rec.calls.filter((c) => c.method === 'POST' && c.path === '/api/saved-areas').length).toBe(1);
	await menu.getByRole('button', { name: 'Cancel' }).click();
	await page.keyboard.press('Escape');
	await expect(menu).toHaveCount(0);

	// Move away. A click on the area zooms back to it.
	await jump(page, [-116.2, 43.6], 10);
	await (await areasButton(page)).click();
	await menu.getByRole('button', { name: /^Downtown SLC/ }).click();
	await expect.poll(async () => Math.abs((await center(page))[0] + 111.88)).toBeLessThan(0.05);

	// Rename.
	await (await areasButton(page)).click();
	await menu.getByRole('button', { name: 'Rename Downtown SLC' }).click();
	await menu.getByLabel('Area name').fill('SLC core');
	await menu.getByRole('button', { name: 'Save', exact: true }).click();
	await expect(menu.getByRole('button', { name: /^SLC core/ })).toBeVisible();
	expect(rec.calls.find((c) => c.method === 'PATCH')).toMatchObject({ path: '/api/saved-areas/3', body: { name: 'SLC core' } });
	await expect(await areasButton(page)).toHaveText(/SLC core/);

	// The selection stays after a reload.
	await page.keyboard.press('Escape');
	await page.reload();
	await waitForMap(page, 'openfreemap');
	await expect(await areasButton(page)).toHaveText(/SLC core/);

	// Delete: the selected area goes, and the selection clears.
	await (await areasButton(page)).click();
	await menu.getByRole('button', { name: 'Delete SLC core' }).click();
	await menu.getByRole('button', { name: 'Delete', exact: true }).click();
	await expect(menu.locator('li.item')).toHaveCount(2);
	expect(rec.calls.find((c) => c.method === 'DELETE')).toMatchObject({ path: '/api/saved-areas/3' });
	await expect(await areasButton(page)).toHaveText(/^\s*All areas/);
	await expect.poll(() => prefs.area).toBeNull();
	await expect.poll(() => rendered(page, ['saved-area-line'])).toBe(0);

	// "None" clears a selection.
	await menu.getByRole('button', { name: /^Utah/ }).click();
	await expect(await areasButton(page)).toHaveText(/Utah/);
	await (await areasButton(page)).click();
	await menu.getByTestId('area-none').click();
	await expect(await areasButton(page)).toHaveText(/^\s*All areas/);
	await noHorizontalScroll(page);
	expectOnlyAllowedHosts(net, baseURL!);
});

test('draw an area: click the points, finish, name it', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	const rec = await mockAreas(context);
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	await (await areasButton(page)).click();
	await page.getByTestId('saved-areas-menu').getByRole('button', { name: 'Draw area…' }).click();
	const bar = page.getByTestId('draw-bar');
	await expect(bar).toContainText('0 points');
	const map = (await page.getByTestId('map').boundingBox())!;
	const cx = map.x + map.width / 2;
	const cy = map.y + map.height / 2;
	for (const [dx, dy] of [
		[-80, -60],
		[80, -60],
		[80, 60],
		[-80, 60]
	]) {
		await page.mouse.click(cx + dx, cy + dy);
	}
	await expect(bar).toContainText('4 points');
	expect(await page.locator('[data-testid="listing-panel"]').count()).toBe(0);
	await bar.getByRole('button', { name: 'Finish' }).click();
	await expect(bar).toHaveCount(0);
	const menu = page.getByTestId('saved-areas-menu');
	await menu.getByLabel('Name the drawn area').fill('Drawn block');
	await menu.getByRole('button', { name: 'Save', exact: true }).click();
	await expect((await areasButton(page))).toHaveText(/Drawn block/);
	const post = rec.calls.find((c) => c.method === 'POST' && c.path === '/api/saved-areas')!;
	const g = post.body!.geometry as { type: string; coordinates: number[][][] };
	expect(g.type).toBe('Polygon');
	expect(g.coordinates[0].length).toBe(5);
	expect(g.coordinates[0][0]).toEqual(g.coordinates[0][4]);
	await waitForMap(page, 'openfreemap');
	await expect.poll(() => rendered(page, ['saved-area-line'])).toBeGreaterThan(0);
	// The draw layers are gone.
	expect(await page.evaluate(() => (window as unknown as { __scoutMap: { map: { getLayer(id: string): unknown } } }).__scoutMap.map.getLayer('draw-area-line'))).toBeUndefined();
});

test('a double-click closes the drawn area, Cancel stops the draw mode', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await mockAreas(context);
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	const zoom = () => page.evaluate(() => (window as unknown as { __scoutMap: { map: { getZoom(): number } } }).__scoutMap.map.getZoom());
	// Cancel.
	await (await areasButton(page)).click();
	await page.getByTestId('saved-areas-menu').getByRole('button', { name: 'Draw area…' }).click();
	await page.getByTestId('draw-bar').getByRole('button', { name: 'Cancel' }).click();
	await expect(page.getByTestId('draw-bar')).toHaveCount(0);
	// Double-click.
	await (await areasButton(page)).click();
	await page.getByTestId('saved-areas-menu').getByRole('button', { name: 'Draw area…' }).click();
	const map = (await page.getByTestId('map').boundingBox())!;
	const cx = map.x + map.width / 2;
	const cy = map.y + map.height / 2;
	const before = await zoom();
	await page.mouse.click(cx - 70, cy - 50);
	await page.mouse.click(cx + 70, cy - 50);
	await page.mouse.dblclick(cx, cy + 60);
	// The double-click does not zoom the map. It closes the polygon and asks for the name.
	await expect(page.getByTestId('saved-areas-menu').getByLabel('Name the drawn area')).toBeVisible();
	expect(Math.abs((await zoom()) - before)).toBeLessThan(0.01);
	await page.getByTestId('saved-areas-menu').getByRole('button', { name: 'Cancel' }).click();
	await expect((await areasButton(page))).toHaveText(/^\s*All areas/);
});

test('with no Saved Areas API, the dropdown shows no area and the map works', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	await (await areasButton(page)).click();
	await expect(page.getByTestId('saved-areas-menu').locator('li.item')).toHaveCount(0);
	// The AiR thread has no mock here (air.spec.ts mocks it) and shows its own alert. The map shows none.
	await expect(page.locator('[role="alert"]:not([data-testid="air-panel"] *)')).toHaveCount(0);
});

// Owner, 2026-11-18: a selected area filters the map, and drawn segments snap to roads.

type MapHandle = {
	map: {
		project(p: [number, number]): { x: number; y: number };
		getLayer(id: string): unknown;
		queryRenderedFeatures(o?: unknown): { id?: number; properties: { id?: number }; geometry: { type: string; coordinates: number[][] } }[];
	};
};

/** The ids of the listings that the map draws (pills, dots and stacks). */
function listingIds(page: Page): Promise<number[]> {
	return page.evaluate(() => {
		const m = (window as unknown as { __scoutMap: MapHandle }).__scoutMap.map;
		const layers = ['listings-dots', 'listings-dot-icons', 'listings-stacks', 'listings-price'].filter((id) => m.getLayer(id));
		const ids = m.queryRenderedFeatures({ layers }).map((f) => Number(f.id ?? f.properties.id));
		return [...new Set(ids)].sort((a, b) => a - b);
	});
}

/** The page point of a map point. */
async function pageXY(page: Page, p: number[]): Promise<[number, number]> {
	const frame = (await page.getByTestId('map').boundingBox())!;
	const q = await page.evaluate((pt) => (window as unknown as { __scoutMap: MapHandle }).__scoutMap.map.project(pt as [number, number]), p);
	return [frame.x + q.x, frame.y + q.y];
}

/** A point at the precision of the one test tile (zoom 0, extent 4096), as fixture.py to_tile() writes it. */
function tilePoint(lon: number, lat: number): number[] {
	const x = Math.round(((lon + 180) / 360) * 4096) / 4096;
	const r = (lat * Math.PI) / 180;
	const y = Math.round(((1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2) * 4096) / 4096;
	return [x * 360 - 180, (Math.atan(Math.sinh(Math.PI * (1 - 2 * y))) * 180) / Math.PI];
}

/** The test highway: three points with a bend in the middle (fixture.py HIGHWAY). The map must draw it. */
async function highway(page: Page): Promise<number[][]> {
	await expect.poll(() => rendered(page, ['highway'])).toBeGreaterThan(0);
	return [tilePoint(-112.1, 40.5), tilePoint(-111.9, 40.76), tilePoint(-111.85, 41.2)];
}

const lerp = (a: number[], b: number[], t: number) => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t];

test('a selected area hides the listings outside it, None shows them again', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	const rec = await mockAreas(context);
	// Listing 1 is at (-111.88, 40.76). Listing 3 is at (-111.7, 40.6).
	rec.areas.push(box(5, 'SLC core', [-111.92, 40.72, -111.84, 40.8]));
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	await jump(page, [-111.8, 40.68], 10);
	await expect.poll(() => listingIds(page)).toEqual([1, 3]);
	await areasButton(page);
	await (await areasButton(page)).click();
	await page.getByTestId('saved-areas-menu').getByRole('button', { name: /^SLC core/ }).click();
	await jump(page, [-111.8, 40.68], 10);
	await expect.poll(() => listingIds(page)).toEqual([1]);
	const scope = await page.evaluate(() => (window as unknown as { __scoutScope: { snapshot(): Record<string, unknown> } }).__scoutScope.snapshot());
	expect(scope).toMatchObject({ mode: 'saved_area', saved_area_id: 5, saved_area_bounds: [-111.92, 40.72, -111.84, 40.8] });
	await (await areasButton(page)).click();
	await page.getByTestId('saved-areas-menu').getByTestId('area-none').click();
	await jump(page, [-111.8, 40.68], 10);
	await expect.poll(() => listingIds(page)).toEqual([1, 3]);
});

test('a drawn segment snaps to the road between two clicks', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	const rec = await mockAreas(context);
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	await drawView(page);
	const road = await highway(page);
	expect(road.length).toBe(3);
	const bend = road[1];
	await (await areasButton(page)).click();
	await page.getByTestId('saved-areas-menu').getByRole('button', { name: 'Draw area…' }).click();
	const bar = page.getByTestId('draw-bar');
	await expect(bar.getByRole('button', { name: 'Snap' })).toHaveAttribute('aria-pressed', 'true');
	// Two clicks near the road, one on each side of the bend. The segment follows the road through the bend.
	const [x1, y1] = await pageXY(page, lerp(road[0], bend, 0.75));
	const [x2, y2] = await pageXY(page, lerp(bend, road[2], 0.2));
	await page.mouse.click(x1 + 3, y1);
	await page.mouse.click(x2 + 3, y2);
	await expect(bar).toContainText('2 points');
	await expect(page.getByTestId('draw-straight')).toHaveCount(1);
	// A third point away from the road. Its segments stay straight.
	const [x3, y3] = await pageXY(page, [bend[0] + 0.15, bend[1] - 0.06]);
	await page.mouse.click(x3, y3);
	await expect(bar).toContainText('3 points');
	await expect(page.getByTestId('draw-straight')).toHaveCount(1);
	await bar.getByRole('button', { name: 'Finish' }).click();
	const menu = page.getByTestId('saved-areas-menu');
	await menu.getByLabel('Name the drawn area').fill('Along the road');
	await menu.getByRole('button', { name: 'Save', exact: true }).click();
	await expect((await areasButton(page))).toHaveText(/Along the road/);
	const ring = (rec.calls.find((c) => c.method === 'POST' && c.path === '/api/saved-areas')!.body!.geometry as { coordinates: number[][][] }).coordinates[0];
	expect(ring.length).toBeGreaterThanOrEqual(5);
	expect(ring.some((p) => Math.abs(p[0] - bend[0]) < 0.001 && Math.abs(p[1] - bend[1]) < 0.001)).toBe(true);
	await expect(page.getByTestId('draw-straight')).toHaveCount(0);
});

test('straight segments, undo, Escape and a click on the first point', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	const rec = await mockAreas(context);
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	await drawView(page);
	const road = await highway(page);
	const bend = road[1];
	const [x1, y1] = await pageXY(page, lerp(road[0], bend, 0.75));
	const [x2, y2] = await pageXY(page, lerp(bend, road[2], 0.2));
	const [x3, y3] = await pageXY(page, [bend[0] + 0.15, bend[1] - 0.06]);
	const open = async () => {
		await (await areasButton(page)).click();
		await page.getByTestId('saved-areas-menu').getByRole('button', { name: 'Draw area…' }).click();
	};
	const bar = page.getByTestId('draw-bar');

	// The button of a snapped segment makes it straight. Its click adds no point.
	await open();
	await page.mouse.click(x1 + 3, y1);
	await page.mouse.click(x2 + 3, y2);
	await page.getByTestId('draw-straight').click();
	await expect(page.getByTestId('draw-straight')).toHaveCount(0);
	await expect(bar).toContainText('2 points');
	// Undo and Backspace remove points. Escape stops the draw mode.
	await bar.getByRole('button', { name: 'Undo' }).click();
	await expect(bar).toContainText('1 points');
	await page.keyboard.press('Backspace');
	await expect(bar).toContainText('0 points');
	await page.keyboard.press('Escape');
	await expect(bar).toHaveCount(0);

	// Straight: the next segments do not snap. A click on the first point closes the polygon.
	await open();
	await bar.getByRole('button', { name: 'Straight' }).click();
	await expect(bar.getByRole('button', { name: 'Straight' })).toHaveAttribute('aria-pressed', 'true');
	await page.mouse.click(x1 + 3, y1);
	await page.mouse.click(x2 + 3, y2);
	await page.mouse.click(x3, y3);
	await expect(page.getByTestId('draw-straight')).toHaveCount(0);
	await page.mouse.click(x1 + 4, y1 + 1);
	const menu = page.getByTestId('saved-areas-menu');
	await menu.getByLabel('Name the drawn area').fill('Straight one');
	await menu.getByRole('button', { name: 'Save', exact: true }).click();
	await expect((await areasButton(page))).toHaveText(/Straight one/);
	const ring = (rec.calls.find((c) => c.method === 'POST' && c.path === '/api/saved-areas')!.body!.geometry as { coordinates: number[][][] }).coordinates[0];
	expect(ring.length).toBe(4);
});

/**
 * The map view of the draw tests. A phone has two rows of controls at the top and the File strip at the
 * bottom, so it shows the road a little smaller and further north. Each click then lands on the map.
 */
async function drawView(page: Page) {
	if (test.info().project.name === 'phone-375') await jump(page, [-111.84, 40.8], 10);
	else await jump(page, [-111.9, 40.76], 11);
}

// Owner, 2026-11-18 (North SLC): the cursor changed after three clicks, and Save failed with crossing edges.

function cursor(page: Page): Promise<string> {
	return page.evaluate(() => (window as unknown as { __scoutMap: { map: { getCanvas(): HTMLCanvasElement } } }).__scoutMap.map.getCanvas().style.cursor);
}

async function startDraw(page: Page) {
	await (await areasButton(page)).click();
	await page.getByTestId('saved-areas-menu').getByRole('button', { name: 'Draw area…' }).click();
}

test('the draw cursor stays a crosshair over other layers, and the first point shows the close hint', async ({ page, context, baseURL }) => {
	test.skip(test.info().project.name === 'phone-375', 'A phone has no pointer.');
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	const rec = await mockAreas(context);
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	await drawView(page);
	await startDraw(page);
	const bar = page.getByTestId('draw-bar');
	await bar.getByRole('button', { name: 'Straight' }).click();
	// Six clicks: a hexagon away from the road. No point limit stops it.
	// A hexagon left of the map center, clear of the panels at the edges.
	const frame = (await page.getByTestId('map').boundingBox())!;
	const [cx, cy] = [frame.x + frame.width / 2 - 220, frame.y + frame.height / 2 + 20];
	const pts = Array.from({ length: 6 }, (_, i) => [cx + 80 * Math.cos((i * Math.PI) / 3), cy + 80 * Math.sin((i * Math.PI) / 3)]);
	for (const [x, y] of pts.slice(0, 3)) await page.mouse.click(x, y);
	// The pointer over listing 1 (a tap layer) keeps the crosshair. No hover card shows.
	const [lx, ly] = await pageXY(page, [-111.88, 40.76]);
	await page.mouse.move(lx, ly);
	await page.mouse.move(lx + 2, ly + 1);
	expect(await cursor(page)).toBe('crosshair');
	await expect(page.locator('[data-testid="map-peek"], [data-testid="listing-peek"]')).toHaveCount(0);
	for (const [x, y] of pts.slice(3)) await page.mouse.click(x, y);
	await expect(bar).toContainText('6 points');
	expect(await cursor(page)).toBe('crosshair');
	// Near the first point: a pointer and the close hint. A click closes the shape.
	await page.mouse.move(pts[0][0] + 3, pts[0][1]);
	await expect(bar.getByTestId('draw-close-hint')).toBeVisible();
	expect(await cursor(page)).toBe('pointer');
	await page.mouse.click(pts[0][0] + 3, pts[0][1]);
	const menu = page.getByTestId('saved-areas-menu');
	await menu.getByLabel('Name the drawn area').fill('Hexagon');
	await menu.getByRole('button', { name: 'Save', exact: true }).click();
	await expect(page.getByTestId('saved-areas')).toHaveText(/Hexagon/);
	const ring = (rec.calls.find((c) => c.method === 'POST' && c.path === '/api/saved-areas')!.body!.geometry as { coordinates: number[][][] }).coordinates[0];
	expect(ring.length).toBe(7);
});

test('a crossing segment shows red with a fix, and Undo clears it', async ({ page, context, baseURL }) => {
	test.skip(test.info().project.name === 'phone-375', 'The desktop view holds the test road.');
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await mockAreas(context);
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	await drawView(page);
	const road = await highway(page);
	const bend = road[1];
	const [x1, y1] = await pageXY(page, lerp(road[0], bend, 0.75));
	const [x2, y2] = await pageXY(page, lerp(bend, road[2], 0.2));
	// P3 west of the road, P4 east of it: the segment P3 -> P4 crosses the snapped road segment.
	const [x3, y3] = await pageXY(page, [bend[0] - 0.07, bend[1] + 0.04]);
	const [x4, y4] = await pageXY(page, [bend[0] + 0.05, bend[1] - 0.02]);
	await startDraw(page);
	const bar = page.getByTestId('draw-bar');
	await page.mouse.click(x1 + 3, y1);
	await page.mouse.click(x2 + 3, y2);
	await expect(page.getByTestId('draw-straight')).toHaveCount(1);
	await page.mouse.click(x3, y3);
	await expect(bar.getByTestId('draw-crossing')).toHaveCount(0);
	await page.mouse.click(x4, y4);
	await expect(bar.getByTestId('draw-crossing')).toBeVisible();
	await expect(bar.getByTestId('draw-fix')).toHaveText('Make segment 1 straight');
	const bad = await page.evaluate(() => {
		const m = (window as unknown as { __scoutMap: { map: { getSource(id: string): { serialize(): { data: { features: { properties: { kind: string; bad?: boolean; seg?: number } }[] } } } } } }).__scoutMap.map;
		return m
			.getSource('draw-area')
			.serialize()
			.data.features.filter((f) => f.properties.kind === 'line' && f.properties.bad)
			.map((f) => f.properties.seg);
	});
	expect(bad).toContain(0);
	// The fix makes the road segment straight. The straight P1 -> P2 still crosses P3 -> P4, so no fix is left.
	await bar.getByTestId('draw-fix').click();
	await expect(page.getByTestId('draw-straight')).toHaveCount(0);
	await expect(bar.getByTestId('draw-fix')).toHaveCount(0);
	await expect(bar.getByTestId('draw-crossing')).toBeVisible();
	await bar.getByRole('button', { name: 'Undo' }).click();
	await expect(bar.getByTestId('draw-crossing')).toHaveCount(0);
	await expect(bar).toContainText('3 points');
});

test('a new area shows what it adds to the data pulls, and its row shows the data state', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	const rec = await mockAreas(context);
	rec.areas[1] = { ...rec.areas[1], coverage: { state: 'added', searches_per_day: 2, note: null, data: 'loading', parcels: false } };
	rec.areas[0] = { ...rec.areas[0], coverage: { state: 'covered', searches_per_day: 0, note: null, data: 'ready' } };
	// The preview of the new shape. Playwright checks the last route first.
	await context.route('**/api/saved-areas/coverage', (route) =>
		route.fulfill({ contentType: 'application/json', body: JSON.stringify({ state: 'added', searches_per_day: 3, credits_per_day: 4, note: null }) })
	);
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	await (await areasButton(page)).click();
	const menu = page.getByTestId('saved-areas-menu');
	await expect(menu.locator('li.item', { hasText: 'Boise' }).getByTestId('area-status')).toHaveText('Loading data…');
	await expect(menu.locator('li.item', { hasText: 'Utah' }).getByTestId('area-status')).toHaveText('Up to date');
	await expect(menu.locator('li.item', { hasText: 'Boise' }).getByTestId('area-parcels')).toHaveText('No parcel data for this county');
	await expect(menu.locator('li.item', { hasText: 'Utah' }).getByTestId('area-parcels')).toHaveCount(0);
	await menu.getByRole('button', { name: 'Save current view…' }).click();
	await expect(menu.getByTestId('area-coverage-preview')).toHaveText('Adds about 3 searches a day');
});
