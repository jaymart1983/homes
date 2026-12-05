// MOB-01 PWA checks. Run with e2e/run.sh.
// - The manifest and the icons meet the install rules of Chrome and of the iPhone Home Screen.
// - The service worker installs under the E-7 policy and precaches the app files.
// - A push message shows one notification with an app path.
// - "Turn on push" sends the browser subscription to the app with the CSRF token.
// - On an iPhone browser tab (not from the Home Screen) the page shows the install steps.
// The tests replace the push service of the browser. No test sends a request to a push service.
import { expect, test, type Page } from '@playwright/test';
import { cspViolations, guardNetwork, mockApi, recordCsp } from './helpers';

test.use({ serviceWorkers: 'allow' });

// A dummy public key of 65 bytes. The stub push service of the test ignores it.
const VAPID_PUBLIC = 'B' + 'A'.repeat(86);

function pngSize(buf: Buffer): [number, number] {
	expect(buf.subarray(1, 4).toString('ascii')).toBe('PNG');
	return [buf.readUInt32BE(16), buf.readUInt32BE(20)];
}

test('the manifest and the icons meet the install rules', async ({ page, request, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	const res = await request.get('/manifest.webmanifest');
	expect(res.status()).toBe(200);
	expect(res.headers()['content-type']).toContain('application/manifest+json');
	const m = await res.json();
	expect(m).toMatchObject({ name: 'Scout Guide', short_name: 'Scout', start_url: '/', scope: '/', display: 'standalone' });
	const sizes: Record<string, string> = {};
	for (const icon of m.icons) {
		const r = await request.get(icon.src);
		expect(r.status()).toBe(200);
		expect(r.headers()['content-type']).toBe('image/png');
		const [w, h] = pngSize(await r.body());
		expect(`${w}x${h}`).toBe(icon.sizes);
		sizes[`${icon.sizes} ${icon.purpose}`] = icon.src;
	}
	expect(Object.keys(sizes).sort()).toEqual(['192x192 any', '512x512 any', '512x512 maskable']);
	const apple = await request.get('/icons/apple-touch-icon.png');
	expect(pngSize(await apple.body())).toEqual([180, 180]);

	await page.goto('/admin/settings');
	await expect(page.locator('link[rel="manifest"]')).toHaveAttribute('href', '/manifest.webmanifest?v=2');
	await expect(page.locator('link[rel="apple-touch-icon"]')).toHaveAttribute('href', /\/icons\/apple-touch-icon\.png$/);
	await expect(page.locator('meta[name="apple-mobile-web-app-capable"]')).toHaveAttribute('content', 'yes');
});

async function swReady(page: Page): Promise<string | null> {
	return page.evaluate(async () => {
		const reg = await navigator.serviceWorker.ready;
		return reg.active?.state ?? null;
	});
}

test('the service worker installs under the policy, precaches the app and shows a push', async ({ page, context, baseURL }) => {
	await recordCsp(page);
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/admin/settings');
	await expect.poll(() => swReady(page), { timeout: 20_000 }).toBe('activated');
	const cached = await page.evaluate(async () => {
		const keys = await caches.keys();
		const shell = keys.find((k) => k.startsWith('scout-shell-'));
		if (!shell) return [];
		return (await (await caches.open(shell)).keys()).map((r) => new URL(r.url).pathname);
	});
	// The manifest stays out of the cache. The server sets its app name.
	expect(cached).not.toContain('/manifest.webmanifest');
	expect(cached).toContain('/icons/icon-192.png');
	expect(cached.some((p) => p.startsWith('/_app/immutable/'))).toBe(true);
	expect(cached.some((p) => p.startsWith('/api/') || p.startsWith('/map/'))).toBe(false);

	// The headless test browser refuses notifications. A stub in the service worker records each call.
	const worker = context.serviceWorkers().find((w) => w.url().endsWith('/service-worker.js'));
	expect(worker).toBeTruthy();
	await worker!.evaluate(() => {
		const g = globalThis as unknown as { __notes: unknown[] };
		g.__notes = [];
		ServiceWorkerRegistration.prototype.showNotification = async function (title: string, options?: NotificationOptions) {
			g.__notes.push({ title, body: options?.body, tag: options?.tag, data: options?.data });
		};
	});
	// Deliver one push message to the service worker through the browser protocol.
	const cdp = await context.newCDPSession(page);
	const { registrations } = await new Promise<{ registrations: { registrationId: string; scopeURL: string }[] }>((resolve) => {
		cdp.on('ServiceWorker.workerRegistrationUpdated', (e) => resolve(e as { registrations: { registrationId: string; scopeURL: string }[] }));
		void cdp.send('ServiceWorker.enable');
	});
	const reg = registrations.find((r) => r.scopeURL.startsWith(baseURL!));
	expect(reg).toBeTruthy();
	await cdp.send('ServiceWorker.deliverPushMessage', {
		origin: new URL(baseURL!).origin,
		registrationId: reg!.registrationId,
		data: JSON.stringify({ title: 'New match: East bench', body: '9 New St', url: 'https://www.redfin.com/x', tag: 'ss-1' })
	});
	await expect
		.poll(() => worker!.evaluate(() => (globalThis as unknown as { __notes: unknown[] }).__notes))
		.toEqual([{ title: 'New match: East bench', body: '9 New St', tag: 'ss-1', data: { url: '/' } }]);
	expect(await cspViolations(page)).toEqual([]);
});

test('turn on push sends the subscription with the CSRF token', async ({ page, context, baseURL }) => {
	await context.addCookies([{ name: '__Host-scout_csrf', value: 'csrf-test', url: baseURL! }]).catch(() => {
		// The test server uses http. A __Host- cookie needs https. The CSRF check then uses the empty value.
	});
	await page.addInitScript(() => {
		// The test browser has no push service. This stub stands in for it.
		const sub = {
			endpoint: 'https://fcm.googleapis.com/fcm/send/e2e-test',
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
	const posted: { body: unknown; csrf: string | undefined }[] = [];
	const devices: unknown[] = [];
	await context.route(/\/api\/push\//, async (route) => {
		const req = route.request();
		const path = new URL(req.url()).pathname;
		const json = (body: unknown, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
		if (path === '/api/push/config') return json({ public_key: VAPID_PUBLIC, provider_enabled: true });
		if (path === '/api/push/subscriptions' && req.method() === 'GET') return json({ subscriptions: devices });
		if (path === '/api/push/subscriptions' && req.method() === 'POST') {
			posted.push({ body: req.postDataJSON(), csrf: req.headers()['x-csrf-token'] });
			const row = { id: 5, platform: 'web', device_label: 'Computer, Chrome', service_host: 'fcm.googleapis.com', created_at: '2026-11-14T10:00:00Z', last_success_at: null, failure_count: 0, disabled_at: null };
			devices.splice(0, devices.length, row);
			return json({ subscription: row }, 201);
		}
		if (path === '/api/push/test') return json({ queued: 1 });
		return json({ detail: 'No mock.' }, 404);
	});
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/admin/settings');
	await expect.poll(() => swReady(page), { timeout: 20_000 }).toBe('activated');
	await page.getByTestId('push-enable').click();
	await expect(page.getByRole('status')).toContainText('Push is on for this device.');
	expect(posted).toHaveLength(1);
	expect(posted[0].body).toEqual({
		endpoint: 'https://fcm.googleapis.com/fcm/send/e2e-test',
		keys: { p256dh: 'BPx-test-p256dh', auth: 'test-auth' },
		device_label: expect.stringContaining('Chrome'),
		// The tap "Turn on push" sends renew false. Only the daily sync sends renew true.
		renew: false
	});
	expect(posted[0].csrf).toBeDefined();
	await expect(page.getByTestId('push-settings')).toContainText('(this device)');
	await page.getByTestId('push-test').click();
	await expect(page.getByRole('status')).toContainText('1 device');
});

test.describe('iPhone browser tab', () => {
	test.use({
		userAgent:
			'Mozilla/5.0 (iPhone; CPU iPhone OS 18_4 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.4 Mobile/15E148 Safari/604.1'
	});

	test('the settings page shows the Home Screen steps', async ({ page, context, baseURL }) => {
		await mockApi(context);
		await context.route(/\/api\/push\//, (route) =>
			route.fulfill({ contentType: 'application/json', body: JSON.stringify(route.request().url().includes('config') ? { public_key: VAPID_PUBLIC, provider_enabled: true } : { subscriptions: [] }) })
		);
		await guardNetwork(context, baseURL!, 'mock');
		await page.goto('/admin/settings');
		await expect(page.getByTestId('push-install-hint')).toContainText('Add to Home Screen');
		await expect(page.getByTestId('push-enable')).toHaveCount(0);
	});
});
