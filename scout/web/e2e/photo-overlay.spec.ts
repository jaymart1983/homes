// Browser checks of the map hover card and of the full-screen photo overlay (owner, 2026-11-18).
// - Hover card: a pin shows the card after a short wait. Pointer leave, a map move and a click hide it.
//   A touch screen shows no card.
// - Panel photo grid: an outline and a large preview on hover. A tap opens the overlay lightbox at that photo.
// - Overlay: a grid of tiles (2x on hover), a lightbox with arrows, keys, zoom and pan, and the listing data column
//   with the Research tab. Escape closes the lightbox, then the overlay. The map and the listing panel stay.
// The signed photo proxy is answered here with a test image. No request leaves the test computer.
import { expect, test, type BrowserContext, type Page } from '@playwright/test';
import { guardNetwork, mapCenter, mockApi, waitForMap } from './helpers';

const PROXY = 'https://img.scoutguide.net';
const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=', 'base64');
const POINT: [number, number] = [-111.88, 40.76];
const medium = (i: number) => `${PROXY}/r/m/photo/48/a_${i}.jpg?e=1&s=x`;
const large = (i: number) => `${PROXY}/r/l/photo/48/a_${i}.jpg?e=1&s=x`;

const PROPS = {
	address_line: '1 Test St',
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
	legacy: false,
	source: 'realtyapi-redfin'
};
const LISTINGS = { type: 'FeatureCollection', features: [{ type: 'Feature', id: 1, geometry: { type: 'Point', coordinates: POINT }, properties: PROPS }] };
const DETAIL = {
	id: 1,
	lat: POINT[1],
	lon: POINT[0],
	...PROPS,
	list_date: '2026-11-01',
	detail: { description: 'Bright home with a large yard.' },
	portal_links: [],
	photos: { count: 3, passes_filter: true, reason: null, message: null, proxy_ready: true, cover: { seq: 0, medium: medium(0), large: large(0) } },
	events: []
};

/** Two listings with overlapping pills (owner, 2026-11-18). 719K has the higher rank, so it draws on top. */
const NEAR: [number, number] = [POINT[0] + 0.0004, POINT[1]];
const PAIR = [
	{ id: 7, coordinates: POINT, list_price: 718700, address_line: '11554 S Dorian Dr' },
	{ id: 8, coordinates: NEAR, list_price: 1088000, address_line: '11524 S Silver Pond Dr W' }
];

async function mockListing(ctx: BrowserContext, pair = false): Promise<{ cards: number; paths: string[] }> {
	const calls = { cards: 0, paths: [] as string[] };
	const listings = pair
		? {
				type: 'FeatureCollection',
				features: PAIR.map(({ id, coordinates, ...p }) => ({ type: 'Feature', id, geometry: { type: 'Point', coordinates }, properties: { ...PROPS, ...p } }))
			}
		: LISTINGS;
	await ctx.route(/\/api\//, async (route) => {
		const url = new URL(route.request().url());
		const path = url.pathname;
		calls.paths.push(path);
		const json = (body: unknown) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
		// Listing 1 has a File, so the action button is "Open File".
		if (path === '/api/files' && url.searchParams.get('listing_id') === '1') return json({ files: [{ id: 5, title: '1 Test St', kind: 'house', version: 1, status: 'active' }] });
		if (path === '/api/listings.geojson') return json(listings);
		const two = PAIR.find((l) => path === `/api/listings/${l.id}`);
		if (pair && two) return json({ ...DETAIL, id: two.id, lon: two.coordinates[0], list_price: two.list_price, address_line: two.address_line });
		if (path === '/api/marks') return json({ marks: [] });
		if (path === '/api/listings/1/research') return json({ listing_id: 1, label: 'Research', status: null, agents_paused: false, versions: [], report: null });
		if (path === '/api/listings/1') return json(DETAIL);
		if (path === '/api/listings/1/photos')
			return json({ listing_id: 1, filter: { passes: true, reason: null, message: null }, proxy_ready: true, photos: [0, 1, 2].map((seq) => ({ seq, medium: medium(seq), large: large(seq) })) });
		if (path === '/api/listings/cards') {
			calls.cards++;
			return json({ cards: [{ id: 1, address: '1 Test St', city: 'Salt Lake City', price: 450000, beds: 3, baths: 2, sqft: 1800, status: 'active', lat: POINT[1], lon: POINT[0], thumb: medium(0) }] });
		}
		return route.fallback();
	});
	await ctx.route(`${PROXY}/**`, (route) => route.fulfill({ status: 200, contentType: 'image/png', body: PNG }));
	return calls;
}

async function setup(page: Page, context: BrowserContext, baseURL: string, path = '/', pair = false) {
	await mockApi(context);
	await guardNetwork(context, baseURL, 'mock');
	const calls = await mockListing(context, pair);
	await page.goto(path);
	await waitForMap(page, 'openfreemap');
	return calls;
}

type DebugMap = { map: { jumpTo(o: unknown): void; project(c: [number, number]): { x: number; y: number } } };

async function jump(page: Page, center: [number, number], zoom: number) {
	await page.evaluate(([c, z]) => (window as unknown as { __scoutMap: DebugMap }).__scoutMap.map.jumpTo({ center: c, zoom: z }), [center, zoom] as const);
	await waitForMap(page, 'openfreemap');
}

/** The window point of the price pill of listing 1. The pill sits above its point. */
async function pillPoint(page: Page, at: [number, number] = POINT): Promise<{ x: number; y: number }> {
	const box = (await page.getByTestId('map').boundingBox())!;
	const p = await page.evaluate((c) => (window as unknown as { __scoutMap: DebugMap }).__scoutMap.map.project(c), at);
	return { x: box.x + p.x, y: box.y + p.y - 12 };
}

test('hover card on a listing pin: shows after a short wait, hides on leave, map move and click', async ({ page, context, baseURL }) => {
	test.skip(test.info().project.name === 'phone-375', 'A phone has no hover card.');
	const calls = await setup(page, context, baseURL!);
	await jump(page, POINT, 15);
	const card = page.getByTestId('listing-peek');
	const pin = await pillPoint(page);

	await page.mouse.move(pin.x, pin.y);
	// The card waits about 150 ms, so a sweep across the map shows no card.
	expect(await card.count()).toBe(0);
	await expect(card).toBeVisible();
	await expect(card).toContainText('$450,000');
	await expect(card).toContainText('1 Test St, Salt Lake City');
	await expect(card).toContainText('3 bd · 2 ba · 1,800 sq ft');
	await expect(card.locator('img')).toHaveAttribute('src', medium(0));
	await expect(card.locator('img')).toHaveAttribute('referrerpolicy', 'no-referrer');
	expect(calls.cards).toBe(1);

	// Pointer leave: the card hides.
	await page.mouse.move(pin.x - 200, pin.y + 150);
	await expect(card).toHaveCount(0);

	// A map move hides the card.
	await page.mouse.move(pin.x, pin.y);
	await expect(card).toBeVisible();
	await page.evaluate(() => (window as unknown as { __scoutMap: { map: { panBy(o: [number, number], a: unknown): void } } }).__scoutMap.map.panBy([0, 1], { duration: 0 }));
	await expect(card).toHaveCount(0);

	// A click hides the card and opens the listing panel as before.
	await jump(page, POINT, 15);
	const again = await pillPoint(page);
	await page.mouse.move(again.x - 1, again.y);
	await page.mouse.move(again.x, again.y);
	await expect(card).toBeVisible();
	await page.mouse.click(again.x, again.y);
	await expect(card).toHaveCount(0);
	await expect(page.getByTestId('listing-panel')).toContainText('$450,000');
});

test('overlapping pills: the click opens the listing of the hover card', async ({ page, context, baseURL }) => {
	test.skip(test.info().project.name === 'phone-375', 'A phone has no hover card.');
	await setup(page, context, baseURL!, '/', true);
	await jump(page, POINT, 15);
	const card = page.getByTestId('listing-peek');
	const panel = page.getByTestId('listing-panel');
	const a0 = await pillPoint(page);
	const b0 = await pillPoint(page, NEAR);
	// The pills overlap: 719K is on top of the left part of 1.09M.
	expect(b0.x - a0.x).toBeGreaterThan(10);
	expect(b0.x - a0.x).toBeLessThan(30);

	// Points in the overlap and at the edge of the 719K pill, near 1.09M.
	for (const dx of [4, 10, -8]) {
		await jump(page, POINT, 15);
		const a = await pillPoint(page);
		await page.mouse.move(a.x + dx - 1, a.y);
		await page.mouse.move(a.x + dx, a.y);
		await expect(card).toContainText('$718,700');
		await page.mouse.click(a.x + dx, a.y);
		await expect(panel).toContainText('11554 S Dorian Dr');
		await panel.getByRole('button', { name: 'Close' }).click();
		await expect(panel).toHaveCount(0);
	}

	await jump(page, POINT, 15);
	const b = await pillPoint(page, NEAR);

	// The part of 1.09M out of the overlap opens 1.09M. Then the selected pill (on top) opens itself.
	await page.mouse.move(b.x + 14, b.y);
	await expect(card).toContainText('$1,088,000');
	await page.mouse.click(b.x + 14, b.y);
	await expect(panel).toContainText('11524 S Silver Pond Dr W');
	await jump(page, POINT, 15);
	const sel = await pillPoint(page, NEAR);
	await page.mouse.move(sel.x - 12, sel.y - 4);
	await expect(card).toContainText('$1,088,000');
	await page.mouse.click(sel.x - 12, sel.y - 4);
	await expect(panel).toContainText('11524 S Silver Pond Dr W');
});

test('photo grid: pane preview, overlay grid, lightbox zoom and keys, Research tab, close keeps the page', async ({ page, context, baseURL }) => {
	test.skip(test.info().project.name === 'phone-375', 'A phone has no hover preview. The phone test below covers the touch grid.');
	const calls = await setup(page, context, baseURL!, '/?listing=1');
	const panel = page.getByTestId('listing-panel');
	const gallery = panel.getByTestId('gallery');
	const tiles = gallery.getByTestId('gallery-tile');
	await expect(tiles).toHaveCount(3);
	await expect(tiles.nth(2).locator('img')).toHaveAttribute('src', medium(2));
	// Wait until the map stops its move to the listing.
	await page.waitForFunction(() => !(window as unknown as { __scoutMap: { map: { isMoving(): boolean } } }).__scoutMap.map.isMoving());
	await page.waitForTimeout(300);
	const center = await mapCenter(page);
	const scroll = await panel.evaluate((el) => el.scrollTop);

	// Pane grid: 4 tiles in each row. Hover: an accent outline and, after a short wait, a large preview above the tile.
	expect(await gallery.getByTestId('gallery-grid').evaluate((el) => getComputedStyle(el).gridTemplateColumns.split(' ').length)).toBe(4);
	const preview = page.getByTestId('gallery-preview');
	await tiles.nth(1).hover();
	expect(await preview.count()).toBe(0);
	await expect(preview).toBeVisible();
	await expect(preview.getByTestId('gallery-preview-photo')).toHaveAttribute('src', large(1));
	const tileBox = (await tiles.nth(1).boundingBox())!;
	const prevBox = (await preview.boundingBox())!;
	// Owner bug: the preview never changes its size or place after it shows (the large photo arrives later).
	await page.waitForTimeout(500);
	expect(await preview.boundingBox()).toEqual(prevBox);
	expect(prevBox.y + prevBox.height).toBeLessThanOrEqual(tileBox.y - 15);
	expect(await tiles.nth(1).evaluate((el) => getComputedStyle(el, '::after').borderTopWidth)).toBe('3px');
	// The preview moves at once to the next tile. It hides when the pointer leaves the grid.
	await tiles.nth(2).hover();
	await expect(preview.getByTestId('gallery-preview-photo')).toHaveAttribute('src', large(2));
	await page.mouse.move(5, 5);
	await expect(preview).toHaveCount(0);

	// A tap on a tile opens the overlay straight into the lightbox at that photo.
	await tiles.nth(1).click();
	const ov = page.getByTestId('photo-overlay');
	const box = ov.getByTestId('photo-lightbox');
	const photo = box.getByTestId('lightbox-photo');
	const frame = box.getByTestId('lightbox-frame');
	await expect(box).toBeVisible();
	await expect(page).toHaveURL(/\/\?listing=1$/);
	await expect(photo).toHaveAttribute('src', large(1));
	await expect(box.getByTestId('lightbox-pos')).toHaveText('2 / 3');
	const vw = page.viewportSize()!;
	const fb = (await frame.boundingBox())!;
	expect(Math.abs(fb.width - vw.width * 0.92)).toBeLessThan(3);
	expect(Math.abs(fb.height - vw.height * 0.92)).toBeLessThan(3);

	// The arrows and the arrow keys change the photo and wrap.
	await page.keyboard.press('ArrowRight');
	await expect(photo).toHaveAttribute('src', large(2));
	await box.getByRole('button', { name: 'Next photo' }).click();
	await expect(box.getByTestId('lightbox-pos')).toHaveText('1 / 3');
	await page.keyboard.press('ArrowLeft');
	await expect(box.getByTestId('lightbox-pos')).toHaveText('3 / 3');

	// Zoom: a double click gives 2x. A click on the zoomed photo does not close the lightbox. A drag pans it.
	const cx = fb.x + fb.width / 2;
	const cy = fb.y + fb.height / 2;
	await page.mouse.dblclick(cx, cy);
	await expect(frame).toHaveAttribute('data-zoom', '2.00');
	await page.mouse.click(cx, cy);
	await page.waitForTimeout(450);
	await expect(box).toBeVisible();
	const layer = frame.locator('.layer');
	const before = await layer.evaluate((el) => (el as HTMLElement).style.transform);
	await page.mouse.move(cx, cy);
	await page.mouse.down();
	await page.mouse.move(cx + 60, cy + 40, { steps: 4 });
	await page.mouse.up();
	expect(await layer.evaluate((el) => (el as HTMLElement).style.transform)).not.toBe(before);
	await expect(box).toBeVisible();
	// An arrow resets the zoom. A trackpad pinch (wheel with Ctrl) zooms in.
	await page.keyboard.press('ArrowRight');
	await expect(frame).toHaveAttribute('data-zoom', '1.00');
	await page.mouse.move(cx, cy);
	await page.keyboard.down('Control');
	await page.mouse.wheel(0, -60);
	await page.keyboard.up('Control');
	await expect.poll(async () => Number(await frame.getAttribute('data-zoom'))).toBeGreaterThan(1.5);

	// Escape closes the lightbox first. The overlay grid shows.
	await page.keyboard.press('Escape');
	await expect(box).toHaveCount(0);
	await expect(ov).toBeVisible();
	const grid = ov.getByTestId('overlay-thumbs');
	const otiles = grid.getByRole('button');
	await expect(otiles).toHaveCount(3);
	const gw = (await ov.locator('section.gridwrap').boundingBox())!;
	expect(Math.abs(gw.width - vw.width * 0.75)).toBeLessThan(4);

	// The arrow keys move the focus ring from tile to tile.
	await otiles.nth(0).focus();
	await page.keyboard.press('ArrowRight');
	await expect(otiles.nth(1)).toBeFocused();
	await page.keyboard.press('End');
	await expect(otiles.nth(2)).toBeFocused();

	// Hover grows a tile to 2x above its neighbours. The grid does not move.
	const t0 = (await otiles.nth(1).boundingBox())!;
	await otiles.nth(0).hover();
	await expect.poll(() => otiles.nth(0).evaluate((el) => getComputedStyle(el).transform)).toMatch(/^matrix\(2, 0, 0, 2/);
	const t1 = (await otiles.nth(1).boundingBox())!;
	expect(t1.x).toBe(t0.x);

	// A tile opens the lightbox. A click at 1x closes it back to the grid.
	await otiles.nth(0).click();
	await expect(box).toBeVisible();
	await page.mouse.click(cx, cy);
	await expect(box).toHaveCount(0);
	await expect(ov).toBeVisible();

	// The data column: the panel parts, the mortgage section and the Research tab of the round button.
	const side = ov.getByTestId('listing-summary');
	await expect(side).toContainText('$450,000');
	await expect(side.getByTestId('listing-address')).toHaveText('1 Test St, Salt Lake City, UT 84101');
	await expect(side.getByTestId('mortgage-section')).toBeVisible();
	await expect(side).toContainText('Bright home with a large yard.');
	await side.getByTestId('action-research').click();
	await expect(side.getByTestId('tab-research')).toHaveAttribute('aria-selected', 'true');
	await expect(side.getByTestId('research-start')).toHaveText('Start research');
	await expect(side.getByTestId('research-start')).toBeEnabled();
	// The panel behind did not change its tab (the overlay is inside the panel in the DOM, so take the first tab).
	await expect(panel.getByTestId('tab-research').first()).toHaveAttribute('aria-selected', 'false');

	// Escape closes the overlay. The panel is still open, and the map did not move.
	await page.keyboard.press('Escape');
	await expect(ov).toHaveCount(0);
	await expect(panel).toBeVisible();
	expect(await mapCenter(page)).toEqual(center);
	expect(await panel.evaluate((el) => el.scrollTop)).toBe(scroll);

	// A tile, then Escape, shows the overlay grid. The Back button closes the overlay and keeps the page.
	await tiles.nth(0).click();
	await expect(box).toBeVisible();
	await page.keyboard.press('Escape');
	await expect(box).toHaveCount(0);
	await expect(ov).toBeVisible();
	await page.goBack();
	await expect(ov).toHaveCount(0);
	await expect(panel).toContainText('$450,000');
	await expect(page).toHaveURL(/\/\?listing=1$/);

	// "Open File" in the overlay closes the overlay first (the same path as the X), then opens the File window.
	// The history goes back to the entry from before the overlay, so no extra Back entry stays.
	const state = await page.evaluate(() => JSON.stringify(history.state));
	await tiles.nth(0).click();
	await expect(box).toBeVisible();
	await page.keyboard.press('Escape');
	await expect(box).toHaveCount(0);
	await ov.getByRole('button', { name: 'Open File' }).click();
	await expect(ov).toHaveCount(0);
	await expect.poll(() => calls.paths.includes('/api/files/5')).toBe(true);
	expect(await page.evaluate(() => JSON.stringify(history.state))).toBe(state);
	await expect(panel).toBeVisible();
});

test.describe('touch screen', () => {
	test.use({ hasTouch: true, isMobile: true, viewport: { width: 390, height: 844 } });

	test('no hover card, 3 tiles in a pane row, a tap opens a full-screen lightbox with swipe and pinch', async ({ page, context, baseURL }) => {
		const calls = await setup(page, context, baseURL!);
		await jump(page, POINT, 15);
		const pin = await pillPoint(page);
		await page.mouse.move(pin.x, pin.y);
		await page.waitForTimeout(400);
		await expect(page.getByTestId('listing-peek')).toHaveCount(0);
		expect(calls.cards).toBe(0);

		await page.goto('/?listing=1');
		const gallery = page.getByTestId('listing-panel').getByTestId('gallery');
		await expect(gallery.getByTestId('gallery-tile')).toHaveCount(3);
		expect(await gallery.getByTestId('gallery-grid').evaluate((el) => getComputedStyle(el).gridTemplateColumns.split(' ').length)).toBe(3);
		await gallery.getByTestId('gallery-tile').nth(0).tap();
		await expect(page.getByTestId('gallery-preview')).toHaveCount(0);
		const ov = page.getByTestId('photo-overlay');
		await expect(ov).toHaveAttribute('data-layout', 'stack');
		const frame = ov.getByTestId('lightbox-frame');
		const fb = (await frame.boundingBox())!;
		expect(Math.abs(fb.width - 390)).toBeLessThan(2);
		// The X always shows on a touch screen.
		await expect(ov.getByTestId('overlay-close')).toHaveCSS('opacity', '1');
		// A swipe to the left shows the next photo. A pinch zooms in.
		await frame.evaluate((el) => {
			const ev = (type: string, id: number, x: number) => el.dispatchEvent(new PointerEvent(type, { pointerId: id, pointerType: 'touch', isPrimary: id === 1, clientX: x, clientY: 300, bubbles: true }));
			ev('pointerdown', 1, 300);
			ev('pointermove', 1, 250);
			ev('pointerup', 1, 200);
		});
		await expect(ov.getByTestId('lightbox-pos')).toHaveText('2 / 3');
		await frame.evaluate((el) => {
			const ev = (type: string, id: number, x: number) => el.dispatchEvent(new PointerEvent(type, { pointerId: id, pointerType: 'touch', isPrimary: id === 1, clientX: x, clientY: 300, bubbles: true }));
			ev('pointerdown', 1, 150);
			ev('pointerdown', 2, 250);
			ev('pointermove', 2, 350);
			ev('pointerup', 2, 350);
			ev('pointerup', 1, 150);
		});
		await expect(frame).toHaveAttribute('data-zoom', '2.00');
		// Escape closes the lightbox. The overlay grid has 2 tiles in each row and the data below it.
		await page.keyboard.press('Escape');
		const grid = ov.getByTestId('overlay-thumbs');
		await expect(grid).toBeVisible();
		expect(await grid.evaluate((el) => getComputedStyle(el).gridTemplateColumns.split(' ').length)).toBe(2);
		const gb = (await grid.boundingBox())!;
		const db = (await ov.locator('aside.side').boundingBox())!;
		expect(db.y).toBeGreaterThanOrEqual(gb.y + gb.height - 1);
		await ov.getByTestId('overlay-close').tap();
		await expect(ov).toHaveCount(0);
		await expect(page.getByTestId('listing-panel')).toBeVisible();
	});
});
