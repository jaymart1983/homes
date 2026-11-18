// MOB-01 "Drive with me" checks. Run with e2e/run.sh.
// - The mode shows the 4 nearest listings that pass the map filters, nearest first, with the marks.
// - The mode asks for a screen wake lock and releases it at Stop.
// - The mode sends one request (GET /api/drive/marks) at the start, and no request for each position.
import { expect, test, type BrowserContext, type Page } from '@playwright/test';
import { cspViolations, expectOnlyAllowedHosts, guardNetwork, mockApi, noHorizontalScroll, recordCsp, waitForMap } from './helpers';

// Seven listings on a line to the east of the start point (lon -111.9000, lat 40.7600).
// Listing 6 is out of band. The map filters hide it, so the mode never shows it.
const START: [number, number] = [-111.9, 40.76];
const offsets = [
	{ id: 1, dLon: 0.001, price: 450000 },
	{ id: 2, dLon: 0.002, price: 520000 },
	{ id: 3, dLon: 0.003, price: 610000 },
	{ id: 4, dLon: 0.004, price: 700000 },
	{ id: 5, dLon: 0.005, price: 800000 },
	{ id: 6, dLon: 0.0005, price: 2500000 },
	{ id: 7, dLon: 0.02, price: 900000 }
];
const LISTINGS = {
	type: 'FeatureCollection',
	features: offsets.map((o) => ({
		type: 'Feature',
		id: o.id,
		geometry: { type: 'Point', coordinates: [START[0] + o.dLon, START[1]] },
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

async function setup(page: Page, context: BrowserContext, baseURL: string) {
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
	await mockApi(context, { listings: LISTINGS });
	const api: string[] = [];
	await context.route(/\/api\/drive\//, (route) => {
		api.push(new URL(route.request().url()).pathname);
		return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ days: 7, new: [2], price_change: [3] }) });
	});
	page.on('request', (req) => {
		const u = new URL(req.url());
		if (u.pathname.startsWith('/api/')) api.push(`${req.method()} ${u.pathname}`);
	});
	const net = await guardNetwork(context, baseURL, 'mock');
	return { api, net };
}

async function cardIds(page: Page): Promise<number[]> {
	return page.getByTestId('drive-card').evaluateAll((els) => els.map((e) => Number(e.getAttribute('data-id'))));
}

test('the drive mode shows the 4 nearest listings, keeps the screen on and sends no request per position', async ({ page, context, baseURL }) => {
	const { api, net } = await setup(page, context, baseURL!);
	await page.goto('/');
	await waitForMap(page);
	const before = api.length;

	// Owner, 2026-11-18: Drive is in the Profile popup.
	await page.getByTestId('profile-button').click();
	await page.getByTestId('drive-chip').click();
	await expect(page.getByTestId('drive-mode')).toBeVisible();
	await expect.poll(() => cardIds(page)).toEqual([1, 2, 3, 4]);
	await expect(page.getByTestId('drive-status')).toContainText('stays on');
	expect(await page.evaluate(() => (window as unknown as { __wake: string[] }).__wake)).toEqual(['screen']);

	const cards = page.getByTestId('drive-card');
	await expect(cards.nth(0)).toContainText('$450,000');
	await expect(cards.nth(0)).toContainText('1 Drive St');
	await expect(cards.nth(0)).toContainText(/\d+ ft/);
	await expect(cards.nth(1)).toContainText('New');
	await expect(cards.nth(2)).toContainText('Price change');

	// The car moves east. The nearest set changes with no new request.
	await context.setGeolocation({ longitude: START[0] + 0.0042, latitude: START[1], accuracy: 8 });
	await expect.poll(() => cardIds(page)).toEqual([4, 5, 3, 2]);
	await context.setGeolocation({ longitude: START[0] + 0.019, latitude: START[1], accuracy: 8 });
	await expect.poll(() => cardIds(page)).toEqual([7, 5, 4, 3]);
	const during = api.slice(before);
	expect(during.filter((p) => p.includes('/api/drive/marks')).length).toBeGreaterThanOrEqual(1);
	// The Profile popup (where Drive is) loads the AI usage and the notifications once.
	const popup = ['/api/air/usage', '/api/notifications'];
	expect(new Set(during.map((p) => p.replace(/^GET /, '')).filter((p) => !popup.includes(p)))).toEqual(new Set(['/api/drive/marks']));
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
	// Owner, 2026-11-18: Drive is in the Profile popup.
	await page.getByTestId('profile-button').click();
	await page.getByTestId('drive-chip').click();
	await expect.poll(() => cardIds(page)).toEqual([1, 2, 3, 4]);
	await page.getByTestId('drive-card').first().click();
	await expect(page.getByText('1 Test St').first()).toBeVisible();
	// The drive mode stays on under the panel.
	await expect(page.getByTestId('drive-mode')).toHaveCount(1);
});

test('on a 375 px phone the drive mode does not cover the open listing panel', async ({ page, context, baseURL }) => {
	await page.setViewportSize({ width: 375, height: 812 });
	await setup(page, context, baseURL!);
	await page.goto('/');
	await waitForMap(page);
	// Owner, 2026-11-18: Drive is in the Profile popup.
	await page.getByTestId('profile-button').click();
	await page.getByTestId('drive-chip').click();
	await expect.poll(() => cardIds(page)).toEqual([1, 2, 3, 4]);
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
	// The AiR sheet (42 % of the height) and the drive status row take the lower part of the phone screen.
	const box = await panel.boundingBox();
	expect(box!.height).toBeGreaterThan(250);
	await noHorizontalScroll(page);
	// The cards come back when the panel closes.
	await panel.getByRole('button', { name: 'Close' }).click();
	await expect.poll(() => cardIds(page)).toEqual([1, 2, 3, 4]);
});
