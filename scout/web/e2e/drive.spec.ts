// MOB-01 "Drive with me" checks. Run with e2e/run.sh.
// - Owner, 2026-11-18: the left and right columns show the listings within about one block on each side of the
//   road. The map turns heading-up. A location marker shows the car.
// - The mode asks for a screen wake lock and releases it at Stop.
// - The mode sends no request for each position. It loads the marks one time and the card photos one time for
//   each listing.
import { expect, test, type BrowserContext, type Page } from '@playwright/test';
import { cspViolations, expectOnlyAllowedHosts, guardNetwork, mockApi, noHorizontalScroll, recordCsp, waitForMap } from './helpers';

const START: [number, number] = [-111.9, 40.76];
const M_LAT = 111_194.93;
const M_LON = M_LAT * Math.cos((START[1] * Math.PI) / 180);

/** The point east and north of START, in meters. */
function at(east: number, north: number): [number, number] {
	return [START[0] + east / M_LON, START[1] + north / M_LAT];
}

function collection(rows: { id: number; at: [number, number]; price: number }[]) {
	return {
		type: 'FeatureCollection',
		features: rows.map((o) => ({
			type: 'Feature',
			id: o.id,
			geometry: { type: 'Point', coordinates: o.at },
			properties: {
				address_line: `${o.id} Drive St`,
				city: 'Salt Lake City',
				list_price: o.price,
				beds: 3,
				baths: 2,
				sqft: 1800,
				list_date: '2026-11-01',
				status: 'active',
				in_band: o.price <= 1200000,
				price_known: true,
				is_builder_plan: false,
				source: 'realtyapi-redfin',
				legacy: false
			}
		}))
	};
}

// Seven listings on a line to the east of START. Listing 6 is out of band. The map filters hide it.
const LINE = collection(
	[
		{ id: 1, dLon: 0.001, price: 450000 },
		{ id: 2, dLon: 0.002, price: 520000 },
		{ id: 3, dLon: 0.003, price: 610000 },
		{ id: 4, dLon: 0.004, price: 700000 },
		{ id: 5, dLon: 0.005, price: 800000 },
		{ id: 6, dLon: 0.0005, price: 2500000 },
		{ id: 7, dLon: 0.02, price: 900000 }
	].map((o) => ({ id: o.id, at: [START[0] + o.dLon, START[1]] as [number, number], price: o.price }))
);

// An east-west street through START. North of it (the left side when the car drives east): 11 to 17.
// South of it (the right side): 21, 22, 23.
const STREET = collection([
	{ id: 11, at: at(30, 25), price: 450000 },
	{ id: 12, at: at(70, 25), price: 520000 },
	{ id: 13, at: at(110, 25), price: 610000 },
	{ id: 14, at: at(320, 25), price: 700000 },
	{ id: 15, at: at(130, 25), price: 710000 },
	{ id: 16, at: at(170, 25), price: 720000 },
	{ id: 17, at: at(210, 25), price: 730000 },
	{ id: 21, at: at(50, -25), price: 800000 },
	{ id: 22, at: at(90, -25), price: 900000 },
	{ id: 23, at: at(-60, -25), price: 950000 }
]);

async function setup(page: Page, context: BrowserContext, baseURL: string, listings: unknown = LINE) {
	await recordCsp(page);
	await context.grantPermissions(['geolocation']);
	await context.setGeolocation({ longitude: START[0], latitude: START[1], accuracy: 8 });
	await page.addInitScript(() => {
		const w = window as unknown as { __wake: string[] };
		w.__wake = [];
		const sentinel = {
			released: false,
			type: 'screen',
			listeners: [] as (() => void)[],
			addEventListener(_t: string, fn: () => void) {
				this.listeners.push(fn);
			},
			removeEventListener() {},
			async release() {
				w.__wake.push('release');
				this.released = true;
				this.listeners.forEach((fn) => fn());
			}
		};
		Object.defineProperty(Navigator.prototype, 'wakeLock', {
			configurable: true,
			get: () => ({
				request: async (type: string) => {
					w.__wake.push(type);
					return sentinel;
				}
			})
		});
	});
	await mockApi(context, { listings });
	const api: string[] = [];
	await context.route(/\/api\/drive\//, (route) => {
		api.push(new URL(route.request().url()).pathname);
		return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ days: 7, new: [2, 11], price_change: [3, 21] }) });
	});
	await context.route(/\/api\/listings\/cards/, (route) => {
		const ids = (new URL(route.request().url()).searchParams.get('ids') ?? '').split(',').map(Number);
		const cards = ids.map((id) => ({ id, address: `${id} Drive St`, city: null, price: null, beds: 3, baths: 2, sqft: 1800, status: 'active', lat: null, lon: null, thumb: null }));
		return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ cards }) });
	});
	page.on('request', (req) => {
		const u = new URL(req.url());
		if (u.pathname.startsWith('/api/')) api.push(`${req.method()} ${u.pathname}`);
	});
	const net = await guardNetwork(context, baseURL, 'mock');
	return { api, net };
}

async function startDrive(page: Page) {
	// Owner, 2026-11-18: Drive is in the Profile popup.
	await page.getByTestId('profile-button').click();
	await page.getByTestId('drive-chip').click();
	await expect(page.getByTestId('drive-mode')).toBeVisible();
}

async function sideIds(page: Page, side: 'left' | 'right'): Promise<number[]> {
	return page
		.getByTestId(`drive-${side}`)
		.getByTestId('drive-card')
		.evaluateAll((els) => els.map((e) => Number(e.getAttribute('data-id'))));
}

/** The ids of the cards that the stack of a side shows now (not scrolled out of the stack). */
async function shownInStack(page: Page, side: 'left' | 'right'): Promise<number[]> {
	return page.getByTestId(`drive-stack-${side}`).evaluate((stack) => {
		const box = stack.getBoundingClientRect();
		return [...stack.querySelectorAll('[data-testid="drive-card"]')]
			.filter((c) => {
				const r = c.getBoundingClientRect();
				return r.top >= box.top - 1 && r.bottom <= box.bottom + 1;
			})
			.map((c) => Number(c.getAttribute('data-id')));
	});
}

/** Send one GPS fix and wait until the mode has it. */
async function fixAt(page: Page, context: BrowserContext, p: [number, number]) {
	const mode = page.getByTestId('drive-mode');
	const n = Number(await mode.getAttribute('data-fixes'));
	// The speed comes from the time between fixes. Keep the fixes apart in time.
	await page.waitForTimeout(150);
	await context.setGeolocation({ longitude: p[0], latitude: p[1], accuracy: 8 });
	await expect(mode).toHaveAttribute('data-fixes', String(n + 1));
}

function bearing(page: Page): Promise<number> {
	return page.evaluate(() => (window as unknown as { __scoutMap: { map: { getBearing(): number } } }).__scoutMap.map.getBearing());
}

test('driving along a street fills the left and right stacks and turns the map heading-up', async ({ page, context, baseURL }) => {
	await setup(page, context, baseURL!, STREET);
	await context.setGeolocation({ longitude: at(-80, 0)[0], latitude: at(-80, 0)[1], accuracy: 8 });
	await page.goto('/');
	await waitForMap(page);
	await startDrive(page);
	// From 700 px the stacks float at the sides. A 375 px phone shows the strips under the map.
	const phone = page.viewportSize()!.width < 700;
	await expect(page.getByTestId('drive-mode')).toHaveAttribute('data-layout', phone ? 'strips' : 'columns');
	await expect(page.getByTestId('drive-mode')).toHaveAttribute('data-fixes', /[1-9]/);
	await expect(page.getByTestId('drive-finding')).toHaveCount(0);
	// Drive east in steps of 20 m.
	for (const east of [-60, -40, -20, 0, 20, 40]) await fixAt(page, context, at(east, 0));

	// North of the street is on the left, south is on the right. Abeam first, then ahead. 14 is over 250 m away.
	// 23 is more than 40 m behind.
	await expect.poll(() => sideIds(page, 'left')).toEqual([11, 12, 13, 15, 16, 17]);
	await expect.poll(() => sideIds(page, 'right')).toEqual([21, 22]);
	const left = page.getByTestId('drive-left').getByTestId('drive-card');
	await expect(left.nth(0)).toContainText('$450,000');
	await expect(left.nth(0)).toContainText('11 Drive St');
	await expect(left.nth(0)).toContainText(phone ? '3 bd · 2 ba · 1.8k sf' : '3 bd · 2 ba · 1,800 sq ft');
	await expect(left.nth(0)).toContainText(/\d+ ft · abeam/);
	await expect(left.nth(0)).toContainText('New');
	const right = page.getByTestId('drive-right').getByTestId('drive-card');
	await expect(right.nth(0)).toContainText(/\d+ ft · abeam/);
	await expect(right.nth(0)).toContainText('Price change');
	await expect(right.nth(1)).toContainText(/\d+ ft · ahead/);
	// Each stack shows 4 cards. The left stack has 2 more. A scroll shows them.
	await expect.poll(() => shownInStack(page, 'left')).toEqual([11, 12, 13, 15]);
	await expect(page.getByTestId('drive-more-left')).toHaveText('+2 more');
	await expect(page.getByTestId('drive-more-right')).toHaveCount(0);
	if (phone) {
		await page.getByTestId('drive-stack-left').evaluate((el) => el.scrollBy(0, 600));
	} else {
		await page.getByTestId('drive-stack-left').hover();
		await page.mouse.wheel(0, 600);
	}
	await expect.poll(() => shownInStack(page, 'left')).toContain(17);
	await expect(page.getByTestId('drive-more-left')).toHaveCount(0);
	await page.getByTestId('drive-stack-left').evaluate((el) => el.scrollTo(0, 0));

	// The map turns heading-up: the car drives east, so the bearing is about 90 degrees.
	await expect.poll(async () => Math.abs((await bearing(page)) - 90), { timeout: 5000 }).toBeLessThan(3);
	// The map is at street zoom.
	expect(await page.evaluate(() => (window as unknown as { __scoutMap: { map: { getZoom(): number } } }).__scoutMap.map.getZoom())).toBeGreaterThan(15.9);
	// The location marker shows the heading chevron. The map marks the side of each column listing.
	await expect(page.getByTestId('drive-location')).toHaveAttribute('data-heading', /^(89|90|91)$/);
	await expect(page.getByTestId('drive-heading')).toBeVisible();
	await expect(page.locator('[data-testid="drive-side-tag"][data-side="left"]')).toHaveCount(6);
	await expect(page.locator('[data-testid="drive-side-tag"][data-side="right"]')).toHaveCount(2);
	// The car is in the middle of the map width and low on the map (look-ahead).
	const box = (await page.getByTestId('drive-location').boundingBox())!;
	const vp = page.viewportSize()!;
	expect(Math.abs(box.x + box.width / 2 - vp.width / 2)).toBeLessThan(vp.width * 0.05);
	if (phone) {
		// About 62 % of the free map height between the top bar and the strips.
		const dock = (await page.getByTestId('drive-mode').boundingBox())!;
		const share = (box.y + box.height / 2 - 60) / (dock.y - 60);
		expect(share).toBeGreaterThan(0.55);
		expect(share).toBeLessThan(0.7);
	} else {
		const y = (box.y + box.height / 2) / vp.height;
		expect(y).toBeGreaterThan(0.5);
		expect(y).toBeLessThan(0.7);
	}

	// The compass button changes to north-up.
	await page.getByTestId('drive-compass').click();
	await expect.poll(async () => Math.abs(await bearing(page)), { timeout: 5000 }).toBeLessThan(1);
	await page.getByTestId('drive-compass').click();
	await expect.poll(async () => Math.abs((await bearing(page)) - 90), { timeout: 5000 }).toBeLessThan(3);

	// Stop: north-up and no marker.
	await page.getByTestId('drive-stop').click();
	await expect(page.getByTestId('drive-mode')).toHaveCount(0);
	await expect(page.getByTestId('drive-location')).toHaveCount(0);
	await expect(page.getByTestId('drive-side-tag')).toHaveCount(0);
	await expect.poll(async () => Math.abs(await bearing(page)), { timeout: 5000 }).toBeLessThan(1);
	expect(await cspViolations(page)).toEqual([]);
});

test('the drive mode keeps the screen on and sends no request per position', async ({ page, context, baseURL }) => {
	const { api, net } = await setup(page, context, baseURL!);
	await page.goto('/');
	await waitForMap(page);
	const before = api.length;
	await startDrive(page);
	// No heading yet: the map is north-up, so the listings east of the car are on the right.
	await expect.poll(() => sideIds(page, 'right')).toEqual([1, 2]);
	await expect(page.getByTestId('drive-left')).toContainText('No listings on this side');
	await expect(page.getByTestId('drive-status')).toContainText('stays on');
	expect(await page.evaluate(() => (window as unknown as { __wake: string[] }).__wake)).toEqual(['screen']);
	await expect(page.getByTestId('drive-card').first()).toContainText('1 Drive St');

	// The car moves east. The columns change with no request for each position.
	await fixAt(page, context, [START[0] + 0.0022, START[1]]);
	await expect(page.getByTestId('drive-right')).toContainText('New');
	await expect(page.getByTestId('drive-right')).toContainText('Price change');
	await fixAt(page, context, [START[0] + 0.019, START[1]]);
	await fixAt(page, context, [START[0] + 0.0191, START[1]]);
	await expect.poll(() => sideIds(page, 'right')).toContain(7);
	const during = api.slice(before);
	expect(during.filter((p) => p.includes('/api/drive/marks')).length).toBeGreaterThanOrEqual(1);
	// The Profile popup (where Drive is) loads the AI usage and the notifications once. The cards load their photos.
	const allowed = ['/api/air/usage', '/api/notifications', '/api/drive/marks', '/api/listings/cards'];
	expect(during.map((p) => p.replace(/^GET /, '')).filter((p) => !allowed.includes(p))).toEqual([]);
	await noHorizontalScroll(page);

	await page.getByTestId('drive-stop').click();
	await expect(page.getByTestId('drive-mode')).toHaveCount(0);
	expect(await page.evaluate(() => (window as unknown as { __wake: string[] }).__wake)).toEqual(['screen', 'release']);
	expect(await cspViolations(page)).toEqual([]);
	expectOnlyAllowedHosts(net, baseURL!);
});

test('a tap on a drive card opens the listing panel', async ({ page, context, baseURL }) => {
	await setup(page, context, baseURL!);
	await page.goto('/');
	await waitForMap(page);
	await startDrive(page);
	await expect.poll(() => sideIds(page, 'right')).toEqual([1, 2]);
	await page.getByTestId('drive-card').first().click();
	await expect(page.getByText('1 Test St').first()).toBeVisible();
	// The drive mode stays on under the panel.
	await expect(page.getByTestId('drive-mode')).toHaveCount(1);
});

test('on a 375 px phone the strips sit under the map and the listing panel opens full screen', async ({ page, context, baseURL }) => {
	await page.setViewportSize({ width: 375, height: 812 });
	await setup(page, context, baseURL!);
	await page.goto('/');
	await waitForMap(page);
	await startDrive(page);
	await expect(page.getByTestId('drive-mode')).toHaveAttribute('data-layout', 'strips');
	await expect.poll(() => sideIds(page, 'right')).toEqual([1, 2]);
	// The left strip is in the left half, the right strip in the right half, both in the lower part of the screen.
	const l = (await page.getByTestId('drive-left').boundingBox())!;
	const r = (await page.getByTestId('drive-right').boundingBox())!;
	expect(l.x + l.width).toBeLessThanOrEqual(r.x);
	expect(l.y).toBeGreaterThan(812 / 2);
	// The map goes to street zoom also with one fix only.
	await expect.poll(() => page.evaluate(() => (window as unknown as { __scoutMap: { map: { getZoom(): number } } }).__scoutMap.map.getZoom()), { timeout: 5000 }).toBeGreaterThan(15.9);
	// The car is at about 62 % of the free map height (between the top bar and the strips), in the middle.
	await expect
		.poll(
			async () => {
				const car = (await page.getByTestId('drive-location').boundingBox())!;
				const dock = (await page.getByTestId('drive-mode').boundingBox())!;
				const share = (car.y + car.height / 2 - 60) / (dock.y - 60);
				return Math.abs(car.x + car.width / 2 - 375 / 2) < 8 && share > 0.55 && share < 0.7;
			},
			{ timeout: 5000 }
		)
		.toBe(true);
	await noHorizontalScroll(page);

	await page.getByTestId('drive-card').first().click();
	const panel = page.getByTestId('listing-panel');
	await expect(panel).toBeVisible();
	// The mode shows its status row only. The Stop button stays.
	await expect(page.getByTestId('drive-card')).toHaveCount(0);
	await expect(page.getByTestId('drive-stop')).toBeVisible();
	// The panel ends above the drive mode, so the full panel can scroll into view.
	await expect
		.poll(async () => {
			const p = await panel.boundingBox();
			const d = await page.getByTestId('drive-mode').boundingBox();
			return p && d ? d.y - (p.y + p.height) : -1;
		})
		.toBeGreaterThanOrEqual(0);
	// Full screen: the panel starts at the top.
	// The drive mode shrinks to its status row first. Then the panel grows to its full height.
	await expect.poll(async () => (await panel.boundingBox())?.height ?? 0).toBeGreaterThan(600);
	expect((await panel.boundingBox())!.y).toBeLessThan(40);
	await noHorizontalScroll(page);
	// The strips come back when the panel closes.
	await panel.getByRole('button', { name: 'Close' }).click();
	await expect.poll(() => sideIds(page, 'right')).toEqual([1, 2]);
});

test('a blocked location shows a clear message and no cards', async ({ page, context, baseURL }) => {
	await setup(page, context, baseURL!);
	await context.clearPermissions();
	await page.goto('/');
	await waitForMap(page);
	await startDrive(page);
	await expect(page.getByTestId('drive-finding')).toContainText('Location is blocked');
	await expect(page.getByTestId('drive-card')).toHaveCount(0);
	await expect(page.getByTestId('drive-location')).toHaveCount(0);
	await expect(page.getByTestId('drive-stop')).toBeVisible();
});
