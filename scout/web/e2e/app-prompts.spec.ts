// Banners "Install app" and "Get alerts on this phone?" on the map (owner, 2026-11-19). Phone project only.
// - A browser install event gives the install banner. "Install" calls prompt() of the event.
// - At most one banner shows in each app start.
// - With no subscription and the permission 'default', the push banner shows. "Turn on" stores a subscription.
// - "Not now" hides the push banner at the next start.
// - The banner does not cover the Profile button, the AiR bubble, the File strip or the map controls.
// The test replaces the push service and the install event of the browser.
import { expect, test, type Locator, type Page } from '@playwright/test';
import { guardNetwork, mockApi } from './helpers';

test.use({ serviceWorkers: 'allow' });

const VAPID_PUBLIC = 'B' + 'A'.repeat(86);

type Box = { x: number; y: number; width: number; height: number };

function overlaps(a: Box, b: Box): boolean {
	return a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;
}

async function boxes(loc: Locator): Promise<Box[]> {
	const out: Box[] = [];
	for (const el of await loc.all()) {
		const b = await el.boundingBox();
		if (b) out.push(b);
	}
	return out;
}

async function expectClear(page: Page) {
	const banner = (await page.getByTestId('app-prompt').boundingBox())!;
	expect(banner.x).toBeGreaterThanOrEqual(0);
	expect(banner.x + banner.width).toBeLessThanOrEqual(375);
	const others = [
		...(await boxes(page.getByTestId('profile-button'))),
		...(await boxes(page.locator('[data-testid="air-bubble"] .bubble'))),
		...(await boxes(page.getByTestId('file-stack'))),
		...(await boxes(page.locator('.maplibregl-ctrl-group button')))
	];
	expect(others.length).toBeGreaterThan(1);
	for (const b of others) expect(overlaps(banner, b), JSON.stringify({ banner, b })).toBe(false);
}

test('install and push banners on a phone', async ({ page, context, baseURL }) => {
	test.skip(test.info().project.name !== 'phone-375', 'The banners are for the phone.');
	await page.addInitScript(() => {
		// The test browser has no push service. This stub stands in for it.
		const sub = {
			endpoint: 'https://fcm.googleapis.com/fcm/send/e2e-prompt',
			options: { applicationServerKey: null },
			toJSON() {
				return { endpoint: this.endpoint, expirationTime: null, keys: { p256dh: 'BPx-test-p256dh', auth: 'test-auth' } };
			},
			async unsubscribe() {
				return true;
			}
		};
		let current: typeof sub | null = null;
		PushManager.prototype.subscribe = async function () {
			current = sub;
			return sub as unknown as PushSubscription;
		};
		PushManager.prototype.getSubscription = async function () {
			return current as unknown as PushSubscription | null;
		};
		let perm: NotificationPermission = 'default';
		Object.defineProperty(Notification, 'permission', { configurable: true, get: () => perm });
		Notification.requestPermission = async () => (perm = 'granted');
	});
	await context.grantPermissions(['notifications']);
	await mockApi(context);
	const posted: unknown[] = [];
	await context.route(/\/api\/push\//, async (route) => {
		const req = route.request();
		const path = new URL(req.url()).pathname;
		const json = (body: unknown, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
		if (path === '/api/push/config') return json({ public_key: VAPID_PUBLIC, provider_enabled: true });
		if (path === '/api/push/subscriptions' && req.method() === 'POST') {
			posted.push(req.postDataJSON());
			return json({ subscription: { id: 9, platform: 'web', device_label: 'Android phone, Chrome', service_host: 'fcm.googleapis.com', created_at: '2026-11-19T10:00:00Z', last_success_at: null, failure_count: 0, disabled_at: null } }, 201);
		}
		return json({ subscriptions: [] });
	});
	await guardNetwork(context, baseURL!, 'mock');

	// 1. The browser sends its install event. The install banner shows first.
	await page.goto('/');
	await expect(page.getByTestId('profile-button')).toBeVisible();
	await page.evaluate(() => {
		const w = window as unknown as { __prompted: number };
		w.__prompted = 0;
		const e = new Event('beforeinstallprompt', { cancelable: true }) as Event & Record<string, unknown>;
		e.prompt = async () => void w.__prompted++;
		e.userChoice = Promise.resolve({ outcome: 'dismissed' });
		window.dispatchEvent(e);
	});
	const banner = page.getByTestId('app-prompt');
	await expect(banner).toHaveAttribute('data-kind', 'install');
	await expect(page.locator('.maplibregl-ctrl-group button').first()).toBeVisible();
	await expectClear(page);
	await page.screenshot({ path: test.info().outputPath('install-banner.png') });
	await page.getByTestId('app-prompt-install').click();
	expect(await page.evaluate(() => (window as unknown as { __prompted: number }).__prompted)).toBe(1);
	// One banner in each app start: no push banner now.
	await page.waitForTimeout(500);
	await expect(banner).toHaveCount(0);

	// 2. Next start, no install event: the push banner. "Turn on" stores the subscription.
	await page.reload();
	await expect(banner).toHaveAttribute('data-kind', 'push');
	await expect(banner).toContainText('Get alerts on this phone?');
	await expectClear(page);
	await page.screenshot({ path: test.info().outputPath('push-banner.png') });
	await page.getByTestId('app-prompt-push').click();
	await expect(banner).toHaveCount(0);
	expect(posted).toHaveLength(1);
	expect(posted[0]).toMatchObject({ endpoint: 'https://fcm.googleapis.com/fcm/send/e2e-prompt', renew: false });

	// 3. "Not now" hides the push banner at the next start.
	await page.reload();
	await expect(banner).toHaveAttribute('data-kind', 'push');
	await page.getByTestId('app-prompt-close').click();
	await expect(banner).toHaveCount(0);
	await page.reload();
	await expect(page.getByTestId('profile-button')).toBeVisible();
	await page.waitForTimeout(2500);
	await expect(banner).toHaveCount(0);
});

test.describe('iPhone browser tab', () => {
	test.use({
		userAgent:
			'Mozilla/5.0 (iPhone; CPU iPhone OS 18_4 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.4 Mobile/15E148 Safari/604.1'
	});

	test('the install banner shows the Home Screen hint and stays closed', async ({ page, context, baseURL }) => {
		test.skip(test.info().project.name !== 'phone-375', 'The banners are for the phone.');
		await mockApi(context);
		await guardNetwork(context, baseURL!, 'mock');
		await page.goto('/');
		const banner = page.getByTestId('app-prompt');
		await expect(banner).toHaveAttribute('data-kind', 'ios');
		await page.getByTestId('app-prompt-install').click();
		await expect(page.getByTestId('install-hint')).toHaveText('Tap Share, then Add to Home Screen');
		await expectClear(page);
		await page.screenshot({ path: test.info().outputPath('ios-hint.png') });
		await page.getByTestId('app-prompt-close').click();
		await expect(banner).toHaveCount(0);
		// The menu item stays.
		await page.getByTestId('profile-button').click();
		await page.getByTestId('install-item').click();
		await expect(page.getByTestId('install-item-hint')).toBeVisible();
		await page.reload();
		await expect(page.getByTestId('profile-button')).toBeVisible();
		await page.waitForTimeout(2500);
		await expect(banner).toHaveCount(0);
	});
});
