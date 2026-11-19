// Browser checks of the map hover card and of the full-screen photo overlay (owner, 2026-11-18).
// - Hover card: a pin shows the card after a short wait. Pointer leave, a map move and a click hide it.
//   A touch screen shows no card.
// - Overlay: a tap on the panel photo or "Show all photos" opens it. The keys, the arrows and the thumbnails
//   change the photo. Escape, the X and the Back button close it. The map and the listing panel stay as they were.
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

test('photo overlay: opens in the page, keys and thumbnails move it, close keeps the map and the panel', async ({ page, context, baseURL }) => {
	const calls = await setup(page, context, baseURL!, '/?listing=1');
	const panel = page.getByTestId('listing-panel');
	const gallery = panel.getByTestId('gallery');
	await expect(gallery.getByTestId('gallery-photo').locator('img')).toHaveAttribute('src', medium(0));
	// Wait until the map stops its move to the listing.
	await page.waitForFunction(() => !(window as unknown as { __scoutMap: { map: { isMoving(): boolean } } }).__scoutMap.map.isMoving());
	await page.waitForTimeout(300);
	const center = await mapCenter(page);
	const scroll = await panel.evaluate((el) => el.scrollTop);
	const pages = context.pages().length;

	// A tap on the panel photo opens the overlay in this page, not in a new tab.
	await gallery.getByTestId('gallery-photo').click();
	const ov = page.getByTestId('photo-overlay');
	await expect(ov).toBeVisible();
	expect(context.pages().length).toBe(pages);
	await expect(page).toHaveURL(/\/\?listing=1$/);
	const photo = ov.getByTestId('overlay-photo');
	await expect(photo).toHaveAttribute('src', large(0));
	await expect(photo).toHaveAttribute('referrerpolicy', 'no-referrer');
	await expect(ov.getByTestId('overlay-pos')).toHaveText('1 / 3');
	// The data column reuses the panel parts: the round action buttons, the price, the address and the facts.
	const side = ov.getByTestId('listing-summary');
	await expect(side.getByTestId('listing-actions')).toBeVisible();
	await expect(side).toContainText('$450,000');
	await expect(side.getByTestId('summary-address')).toHaveText('1 Test St, Salt Lake City, UT 84101');
	await expect(side).toContainText('3 beds · 2 baths · 1,800 sq ft');
	await expect(side).toContainText('Bright home with a large yard.');
	const thumbs = ov.getByTestId('overlay-thumbs');
	await expect(thumbs.locator('img')).toHaveCount(3);
	await expect(thumbs.locator('button[aria-current="true"]')).toHaveAttribute('data-i', '0');
	await expect(ov.getByTestId('overlay-newtab')).toHaveAttribute('href', '/listing/1/photos?i=0');
	await expect(ov.getByTestId('overlay-newtab')).toHaveAttribute('target', '_blank');

	// Layout: the photo takes about 3/4 of the width and the height. The strip is under it. The data column is at the right.
	const vw = page.viewportSize()!;
	const stage = (await ov.getByTestId('overlay-stage').boundingBox())!;
	const strip = (await thumbs.boundingBox())!;
	const data = (await ov.locator('aside.side').boundingBox())!;
	expect(Math.abs(stage.width - vw.width * 0.75)).toBeLessThan(4);
	expect(Math.abs(stage.height - vw.height * 0.75)).toBeLessThan(4);
	expect(Math.abs(strip.y - (stage.y + stage.height))).toBeLessThan(2);
	expect(Math.abs(data.x - vw.width * 0.75)).toBeLessThan(4);
	expect(Math.abs(data.height - vw.height)).toBeLessThan(2);

	// Keys: the arrows move and wrap. Home and End go to the ends.
	await page.keyboard.press('ArrowRight');
	await expect(photo).toHaveAttribute('src', large(1));
	await expect(ov.getByTestId('overlay-pos')).toHaveText('2 / 3');
	await expect(thumbs.locator('button[aria-current="true"]')).toHaveAttribute('data-i', '1');
	await page.keyboard.press('ArrowLeft');
	await page.keyboard.press('ArrowLeft');
	await expect(ov.getByTestId('overlay-pos')).toHaveText('3 / 3');
	await page.keyboard.press('Home');
	await expect(ov.getByTestId('overlay-pos')).toHaveText('1 / 3');
	await page.keyboard.press('End');
	await expect(photo).toHaveAttribute('src', large(2));
	await ov.getByRole('button', { name: 'Next photo' }).click();
	await expect(ov.getByTestId('overlay-pos')).toHaveText('1 / 3');
	await thumbs.getByRole('button', { name: 'Photo 2' }).click();
	await expect(photo).toHaveAttribute('src', large(1));
	await expect(ov.getByTestId('overlay-newtab')).toHaveAttribute('href', '/listing/1/photos?i=1');

	// Tab stays in the overlay.
	for (let i = 0; i < 25; i++) {
		await page.keyboard.press('Tab');
		expect(await page.evaluate(() => !!document.activeElement?.closest('[data-testid="photo-overlay"]'))).toBe(true);
	}

	// Escape closes the overlay. The panel is still open on the same photo, and the map did not move.
	await page.keyboard.press('Escape');
	await expect(ov).toHaveCount(0);
	await expect(panel).toBeVisible();
	await expect(gallery.getByTestId('gallery-pos')).toHaveText('2 / 3');
	await expect(gallery.getByTestId('gallery-photo').locator('img')).toHaveAttribute('src', medium(1));
	await expect(gallery.getByTestId('gallery-photo')).toBeFocused();
	expect(await mapCenter(page)).toEqual(center);
	expect(await panel.evaluate((el) => el.scrollTop)).toBe(scroll);

	// "Show all photos" opens it again. The Back button closes it and keeps the page.
	await gallery.getByRole('button', { name: 'Show all 3 photos' }).click();
	await expect(ov).toBeVisible();
	await page.goBack();
	await expect(ov).toHaveCount(0);
	await expect(panel).toContainText('$450,000');
	await expect(page).toHaveURL(/\/\?listing=1$/);
	expect(await mapCenter(page)).toEqual(center);

	// The round X closes it too. It shows on hover.
	await gallery.getByTestId('gallery-photo').click();
	await expect(ov).toBeVisible();
	await ov.getByTestId('overlay-stage').hover();
	await expect(ov.getByTestId('overlay-close')).toHaveCSS('opacity', '1');
	await ov.getByTestId('overlay-close').click();
	await expect(ov).toHaveCount(0);
	await expect(panel).toBeVisible();

	// "Open File" in the overlay closes the overlay first (the same path as the X), then opens the File window.
	// The history goes back to the entry from before the overlay, so no extra Back entry stays.
	const before = await page.evaluate(() => JSON.stringify(history.state));
	await gallery.getByTestId('gallery-photo').click();
	await expect(ov).toBeVisible();
	await ov.getByRole('button', { name: 'Open File' }).click();
	await expect(ov).toHaveCount(0);
	await expect.poll(() => calls.paths.includes('/api/files/5')).toBe(true);
	expect(await page.evaluate(() => JSON.stringify(history.state))).toBe(before);
	await expect(panel).toBeVisible();
});

test.describe('touch screen', () => {
	test.use({ hasTouch: true, isMobile: true, viewport: { width: 390, height: 844 } });

	test('no hover card, and the overlay stacks the photo, the strip and the data', async ({ page, context, baseURL }) => {
		const calls = await setup(page, context, baseURL!);
		await jump(page, POINT, 15);
		const pin = await pillPoint(page);
		await page.mouse.move(pin.x, pin.y);
		await page.waitForTimeout(400);
		await expect(page.getByTestId('listing-peek')).toHaveCount(0);
		expect(calls.cards).toBe(0);

		await page.goto('/?listing=1');
		const gallery = page.getByTestId('listing-panel').getByTestId('gallery');
		await gallery.getByTestId('gallery-photo').tap();
		const ov = page.getByTestId('photo-overlay');
		await expect(ov).toBeVisible();
		await expect(ov).toHaveAttribute('data-layout', 'stack');
		const stage = (await ov.getByTestId('overlay-stage').boundingBox())!;
		const strip = (await ov.getByTestId('overlay-thumbs').boundingBox())!;
		const data = (await ov.locator('aside.side').boundingBox())!;
		expect(strip.y).toBeGreaterThanOrEqual(stage.y + stage.height - 1);
		expect(data.y).toBeGreaterThanOrEqual(strip.y + strip.height - 1);
		expect(Math.abs(stage.width - 390)).toBeLessThan(2);
		// The X always shows on a touch screen.
		await expect(ov.getByTestId('overlay-close')).toHaveCSS('opacity', '1');
		// A swipe to the left shows the next photo.
		await ov.getByTestId('overlay-stage').evaluate((el) => {
			const touch = (x: number) => new Touch({ identifier: 1, target: el, clientX: x, clientY: 100 });
			el.dispatchEvent(new TouchEvent('touchstart', { touches: [touch(300)], changedTouches: [touch(300)], bubbles: true }));
			el.dispatchEvent(new TouchEvent('touchend', { touches: [], changedTouches: [touch(200)], bubbles: true }));
		});
		await expect(ov.getByTestId('overlay-pos')).toHaveText('2 / 3');
		await ov.getByTestId('overlay-close').tap();
		await expect(ov).toHaveCount(0);
		await expect(page.getByTestId('listing-panel')).toBeVisible();
	});
});
