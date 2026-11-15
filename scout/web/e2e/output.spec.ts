// L11 checks: E-7 (the CSP allows the photo proxy host only) and E-9 (the explorer shows photo URLs,
// raw payloads and portal page URLs as plain text). No test sends a request to a portal host.
// The photo proxy host is answered by a test route. The browser never reaches img.scoutguide.net.
import { expect, test, type BrowserContext } from '@playwright/test';
import { cspViolations, guardNetwork, mockApi, noHorizontalScroll, PORTAL_PAGE, recordCsp } from './helpers';

const PROXY = 'https://img.scoutguide.net/r/m/photo/48/islphoto/123/genIslnoResize.12345678_0_1.jpg?e=1767312000&s=test';
// 1 x 1 PNG.
const PNG = Buffer.from(
	'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==',
	'base64'
);
// The server sends portal image URLs in this safe text form (scout.api.output_filter.defang).
const SAFE_PHOTO = 'hxxps://ssl.cdn-redfin[.]com/photo/48/islphoto/123/genIslnoResize.12345678_0_1.jpg';
const SAFE_ZILLOW = 'hxxps://photos.zillowstatic[.]com/fp/abc123-p_e.jpg';
const PORTAL_HOSTS = /redfin\.com|zillow\.com|zillowstatic\.com|realtor\.com|homes\.com|cdn-redfin\.com|rdcpix\.com/;

async function proxyRoute(ctx: BrowserContext) {
	const seen: string[] = [];
	// Registered after guardNetwork, so Playwright checks this route first.
	await ctx.route('https://img.scoutguide.net/**', (route) => {
		seen.push(route.request().url());
		return route.fulfill({ contentType: 'image/png', body: PNG });
	});
	return seen;
}

test.beforeEach(async ({ page }) => {
	await recordCsp(page);
});

test('E-7: the policy allows a signed proxy image and blocks each other image and fetch host', async ({ page, context, baseURL }) => {
	await mockApi(context);
	const net = await guardNetwork(context, baseURL!, 'mock');
	const seen = await proxyRoute(context);
	await page.goto('/admin/settings');
	const loaded = await page.evaluate(
		(src) =>
			new Promise<boolean>((resolve) => {
				const img = new Image();
				img.referrerPolicy = 'no-referrer';
				img.onload = () => resolve(true);
				img.onerror = () => resolve(false);
				img.src = src;
			}),
		PROXY
	);
	expect(loaded).toBe(true);
	expect(seen).toEqual([PROXY]);
	expect(await cspViolations(page)).toEqual([]);

	// An image and a fetch on another host are blocked before the request.
	await page.evaluate(() => {
		const img = new Image();
		img.src = 'https://photos.test.invalid/house.jpg';
		document.body.appendChild(img);
		fetch('https://api.test.invalid/data').catch(() => undefined);
	});
	await expect.poll(() => cspViolations(page)).toContainEqual(expect.stringContaining('photos.test.invalid'));
	await expect.poll(() => cspViolations(page)).toContainEqual(expect.stringContaining('api.test.invalid'));
	expect(net.external.filter((u) => u.includes('.invalid'))).toEqual([]);
});

test('E-9: the explorer shows photo URLs and raw payloads as plain text, with no link and no image', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	const json = (body: unknown) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
	const table = {
		schema: 'core',
		name: 'listing_photo',
		kind: 'table',
		label: null,
		comment: 'Photo URLs of a listing.',
		estimated_rows: 1,
		primary_key: ['listing_id', 'seq'],
		columns: [
			{ name: 'listing_id', type: 'bigint', kind: 'number', comment: null, sortable: true },
			{ name: 'seq', type: 'smallint', kind: 'number', comment: null, sortable: true },
			{ name: 'url_medium', type: 'text', kind: 'text', comment: 'Source URL', sortable: true },
			{ name: 'url_large', type: 'text', kind: 'text', comment: 'Source URL', sortable: true },
			{ name: 'payload', type: 'jsonb', kind: 'json', comment: null, sortable: false }
		]
	};
	await context.route(/\/api\/explorer\/catalog$/, (r) => r.fulfill(json({ schemas: ['core'], tables: [table] })));
	await context.route(/\/api\/explorer\/tables\/core\/listing_photo$/, (r) => r.fulfill(json(table)));
	await context.route(/\/api\/explorer\/tables\/core\/listing_photo\/rows/, (r) =>
		r.fulfill(
			json({
				rows: [
					{ listing_id: 1, seq: 0, url_medium: SAFE_PHOTO, url_large: null, payload: { url: PORTAL_PAGE, photo: SAFE_ZILLOW } },
					{ listing_id: 1, seq: 1, url_medium: '<a href="https://www.redfin.com/">x</a>', url_large: PORTAL_PAGE, payload: null }
				],
				next_cursor: null,
				limit: 100
			})
		)
	);
	await page.goto('/admin/data');
	await page.getByLabel('Table').selectOption('core.listing_photo');
	const grid = page.getByTestId('explorer-grid');
	const safeCell = grid.getByRole('cell', { name: SAFE_PHOTO, exact: true });
	await expect(safeCell).toBeVisible();
	await expect(safeCell).toHaveAttribute('title', /safe text form/);
	await expect(grid.getByRole('cell', { name: PORTAL_PAGE, exact: true })).toBeVisible();
	await expect(grid.getByRole('cell', { name: '<a href="https://www.redfin.com/">x</a>', exact: true })).toBeVisible();
	await expect(grid.getByRole('cell', { name: JSON.stringify({ url: PORTAL_PAGE, photo: SAFE_ZILLOW }), exact: true })).toBeVisible();
	expect(await page.locator('img, picture, source, iframe, video, object, embed').count()).toBe(0);
	expect(await grid.locator('a').count()).toBe(0);
	const portalRefs = await page.evaluate((re) => {
		const rx = new RegExp(re);
		return [...document.querySelectorAll('*')].filter((el) =>
			['href', 'src', 'srcset', 'data', 'poster', 'action'].some((a) => rx.test(el.getAttribute(a) ?? ''))
		).length;
	}, PORTAL_HOSTS.source);
	expect(portalRefs).toBe(0);
	await noHorizontalScroll(page);
	expect(await cspViolations(page)).toEqual([]);
});
