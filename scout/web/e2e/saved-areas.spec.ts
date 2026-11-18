// S5 Saved Areas (AIR-PLAN section 4, "S5 Map"): save the view, select, zoom, rename, delete, draw.
// The tests answer /api/saved-areas with an in-memory list. No request leaves the test server.
import { expect, test, type BrowserContext, type Page } from '@playwright/test';
import { expectOnlyAllowedHosts, guardNetwork, mockApi, noHorizontalScroll, recordCsp, rendered, waitForMap } from './helpers';

type Area = { id: number; name: string; bounds: number[]; geometry: { type: string; coordinates: number[][][] }; source: string; listing_count: number; created_by: number | null };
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
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	const trigger = page.getByTestId('saved-areas');
	await expect(trigger).toHaveText(/Areas/);
	await trigger.click();
	const menu = page.getByTestId('saved-areas-menu');
	// The old quick views are saved areas.
	await expect(menu.locator('li.item')).toHaveCount(2);
	await expect(menu.locator('li.item').first()).toContainText('Utah');

	// A click on an area zooms there and selects it.
	await menu.getByRole('button', { name: /^Boise/ }).click();
	await expect(menu).toHaveCount(0);
	await expect(trigger).toHaveText(/Boise/);
	await expect.poll(async () => (await center(page))[0]).toBeLessThan(-116);
	await waitForMap(page, 'openfreemap');
	await expect.poll(() => rendered(page, ['saved-area-line'])).toBeGreaterThan(0);
	expect(await page.evaluate(() => localStorage.getItem('scout.savedArea'))).toBe('2');

	// Save the current view with a name.
	await jump(page, [-111.88, 40.76], 13);
	await trigger.click();
	await menu.getByRole('button', { name: 'Save current view…' }).click();
	await menu.getByLabel('Name this view').fill('Downtown SLC');
	await menu.getByRole('button', { name: 'Save', exact: true }).click();
	await expect(trigger).toHaveText(/Downtown SLC/);
	const post = rec.calls.find((c) => c.method === 'POST')!;
	expect(post.csrf).not.toBeNull();
	expect(post.body!.name).toBe('Downtown SLC');
	const [w, s, e, n] = post.body!.bounds as number[];
	expect(w < -111.88 && -111.88 < e && s < 40.76 && 40.76 < n).toBe(true);
	expect(await page.evaluate(() => localStorage.getItem('scout.savedArea'))).toBe('3');
	// The selection is the AiR scope.
	const scope = await page.evaluate(() => (window as unknown as { __scoutScope: { snapshot(): { mode: string; saved_area_id: number | null; saved_area_name: string | null } } }).__scoutScope.snapshot());
	expect(scope).toMatchObject({ mode: 'saved_area', saved_area_id: 3, saved_area_name: 'Downtown SLC' });

	// A duplicate name shows an error and sends no request.
	await trigger.click();
	await menu.getByRole('button', { name: 'Save current view…' }).click();
	await menu.getByLabel('Name this view').fill('downtown slc');
	await menu.getByRole('button', { name: 'Save', exact: true }).click();
	await expect(menu.getByRole('alert')).toHaveText('This name is in use.');
	expect(rec.calls.filter((c) => c.method === 'POST').length).toBe(1);
	await menu.getByRole('button', { name: 'Cancel' }).click();
	await page.keyboard.press('Escape');
	await expect(menu).toHaveCount(0);

	// Move away. A click on the area zooms back to it.
	await jump(page, [-116.2, 43.6], 10);
	await trigger.click();
	await menu.getByRole('button', { name: /^Downtown SLC/ }).click();
	await expect.poll(async () => Math.abs((await center(page))[0] + 111.88)).toBeLessThan(0.05);

	// Rename.
	await trigger.click();
	await menu.getByRole('button', { name: 'Rename Downtown SLC' }).click();
	await menu.getByLabel('Area name').fill('SLC core');
	await menu.getByRole('button', { name: 'Save', exact: true }).click();
	await expect(menu.getByRole('button', { name: /^SLC core/ })).toBeVisible();
	expect(rec.calls.find((c) => c.method === 'PATCH')).toMatchObject({ path: '/api/saved-areas/3', body: { name: 'SLC core' } });
	await expect(trigger).toHaveText(/SLC core/);

	// The selection stays after a reload.
	await page.keyboard.press('Escape');
	await page.reload();
	await waitForMap(page, 'openfreemap');
	await expect(trigger).toHaveText(/SLC core/);

	// Delete: the selected area goes, and the selection clears.
	await trigger.click();
	await menu.getByRole('button', { name: 'Delete SLC core' }).click();
	await menu.getByRole('button', { name: 'Delete', exact: true }).click();
	await expect(menu.locator('li.item')).toHaveCount(2);
	expect(rec.calls.find((c) => c.method === 'DELETE')).toMatchObject({ path: '/api/saved-areas/3' });
	await expect(trigger).toHaveText(/^\s*Areas/);
	expect(await page.evaluate(() => localStorage.getItem('scout.savedArea'))).toBeNull();
	await expect.poll(() => rendered(page, ['saved-area-line'])).toBe(0);

	// "None" clears a selection.
	await menu.getByRole('button', { name: /^Utah/ }).click();
	await expect(trigger).toHaveText(/Utah/);
	await trigger.click();
	await menu.getByTestId('area-none').click();
	await expect(trigger).toHaveText(/^\s*Areas/);
	await noHorizontalScroll(page);
	expectOnlyAllowedHosts(net, baseURL!);
});

test('draw an area: click the points, finish, name it', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	const rec = await mockAreas(context);
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	await page.getByTestId('saved-areas').click();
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
	await expect(page.getByTestId('saved-areas')).toHaveText(/Drawn block/);
	const post = rec.calls.find((c) => c.method === 'POST')!;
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
	await page.getByTestId('saved-areas').click();
	await page.getByTestId('saved-areas-menu').getByRole('button', { name: 'Draw area…' }).click();
	await page.getByTestId('draw-bar').getByRole('button', { name: 'Cancel' }).click();
	await expect(page.getByTestId('draw-bar')).toHaveCount(0);
	// Double-click.
	await page.getByTestId('saved-areas').click();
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
	await expect(page.getByTestId('saved-areas')).toHaveText(/^\s*Areas/);
});

test('with no Saved Areas API, the dropdown shows no area and the map works', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	await page.getByTestId('saved-areas').click();
	await expect(page.getByTestId('saved-areas-menu').locator('li.item')).toHaveCount(0);
	// The AiR thread has no mock here (air.spec.ts mocks it) and shows its own alert. The map shows none.
	await expect(page.locator('[role="alert"]:not([data-testid="air-panel"] *)')).toHaveCount(0);
});
