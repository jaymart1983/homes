// Shell checks (AIR-PLAN S2): login, the map as the only main view with the AiR dock and the Profile button,
// the Profile popup, the page frame with Cancel and OK, phone width, explorer (E-9), Admin and Profile pages.
import { expect, test, type Page } from '@playwright/test';
import { cspViolations, guardNetwork, mockApi, noHorizontalScroll, PORTAL_IMAGE, PORTAL_PAGE, recordCsp, USER } from './helpers';

const PORTAL_HOSTS = /redfin\.com|zillow\.com|zillowstatic\.com|realtor\.com|homes\.com|cdn-redfin\.com/;
const AI_ROUTES = /\/api\/ai\//;
const AI_BODY = JSON.stringify({ connections: [], clients: [], register_window: null, on: false, open_until: null, minutes: 15, pending: [] });

test.beforeEach(async ({ page }) => {
	await recordCsp(page);
});

/** Open the Profile popup on the map and return it. */
async function openPopup(page: Page) {
	await page.getByTestId('profile-button').click();
	const popup = page.getByRole('dialog', { name: 'Profile menu' });
	await expect(popup).toBeVisible();
	return popup;
}

/** Expect the element to be fully inside the window. */
async function inWindow(page: Page, box: { x: number; y: number; width: number; height: number } | null) {
	const size = page.viewportSize()!;
	expect(box).not.toBeNull();
	expect(box!.x).toBeGreaterThanOrEqual(0);
	expect(box!.y).toBeGreaterThanOrEqual(0);
	expect(box!.x + box!.width).toBeLessThanOrEqual(size.width);
	expect(box!.y + box!.height).toBeLessThanOrEqual(size.height);
}

test('login with password and TOTP, then the map with the AiR dock and the Profile button, and no nav bar', async ({ page, context, baseURL }) => {
	const api = await mockApi(context, { signedIn: false });
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/');
	await page.getByLabel('Email').fill('owner');
	await page.getByLabel('Password').fill('a test password');
	await page.getByRole('button', { name: 'Log in' }).click();
	await page.getByLabel('Code from the authenticator app').fill('123456');
	await page.getByRole('button', { name: 'Continue' }).click();
	const button = page.getByTestId('profile-button');
	await expect(button).toBeVisible();
	await expect(page.getByTestId('avatar')).toHaveText('OW');
	await expect(page.getByTestId('air-dock')).toHaveCount(1);
	await expect(page.locator('nav[aria-label="Main"]')).toHaveCount(0);
	await expect(page.getByTestId('page-frame')).toHaveCount(0);
	// The CSRF header goes with each change request after the login step.
	expect(api.posts.find((p) => p.path === '/api/auth/totp')).toBeTruthy();
	const b = await button.boundingBox();
	expect(b!.height).toBeGreaterThanOrEqual(44);
	expect(b!.width).toBeGreaterThanOrEqual(44);
	await inWindow(page, b);
	await noHorizontalScroll(page);
	expect(await cspViolations(page)).toEqual([]);
});

test('the Profile popup holds Profile, Feed, Admin, the theme, the notifications and Log out', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/');
	const popup = await openPopup(page);
	await expect(popup.getByRole('navigation', { name: 'Pages' }).getByRole('link')).toHaveText(['Profile', 'Feed', 'Admin']);
	await expect(popup.getByRole('radiogroup', { name: 'Theme' }).getByRole('radio')).toHaveText(['Light', 'Dark', 'System']);
	await expect(popup.getByRole('region', { name: 'Notifications' })).toBeVisible();
	await expect(popup.getByRole('button', { name: 'Log out' })).toBeVisible();
	// No item for the removed views.
	for (const name of ['Plan', 'Mail', 'Compare', 'Map']) await expect(popup.getByRole('link', { name, exact: true })).toHaveCount(0);
	expect(await page.locator('a[href^="/plan"], a[href^="/mail"], a[href^="/compare"]').count()).toBe(0);
	await inWindow(page, await popup.boundingBox());
	await noHorizontalScroll(page);
	// Escape and a click outside close the popup.
	await page.keyboard.press('Escape');
	await expect(popup).toHaveCount(0);
	await openPopup(page);
	await page.mouse.click(5, (page.viewportSize()!.height * 2) / 3);
	await expect(page.getByRole('dialog', { name: 'Profile menu' })).toHaveCount(0);
	expect(await cspViolations(page)).toEqual([]);
});

for (const [name, path, title] of [
	['Profile', '/profile', 'Profile'],
	['Feed', '/feed', 'Feed'],
	['Admin', '/admin/settings', 'Admin']
] as const) {
	for (const action of ['Cancel', 'OK'] as const) {
		test(`${name} opens from the popup in the page frame, and ${action} goes back to the map`, async ({ page, context, baseURL }) => {
			await mockApi(context);
			await context.route(AI_ROUTES, (route) => route.fulfill({ contentType: 'application/json', body: AI_BODY }));
			await guardNetwork(context, baseURL!, 'mock');
			await page.goto('/');
			const popup = await openPopup(page);
			await popup.getByRole('link', { name, exact: true }).click();
			await expect(page).toHaveURL(new RegExp(`${path}$`));
			await expect(popup).toHaveCount(0);
			const frame = page.getByTestId('page-frame');
			await expect(frame.getByTestId('frame-title')).toHaveText(title);
			// A page has no dock and no Profile button.
			await expect(page.getByTestId('air-dock')).toHaveCount(0);
			await expect(page.getByTestId('profile-button')).toHaveCount(0);
			await noHorizontalScroll(page);
			expect(await page.locator('img').count()).toBe(0);
			await frame.getByRole('button', { name: action, exact: true }).click();
			await expect(page).toHaveURL(/\/$/);
			await expect(page.getByTestId('profile-button')).toBeVisible();
			await expect(page.getByTestId('page-frame')).toHaveCount(0);
			expect(await cspViolations(page)).toEqual([]);
		});
	}
}

test('the theme picker sets Light, Dark and System, and the choice stays after a reload', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await page.emulateMedia({ colorScheme: 'light' });
	await page.goto('/');
	const popup = await openPopup(page);
	const themes = popup.getByRole('radiogroup', { name: 'Theme' });
	await expect(themes.getByRole('radio', { name: 'System' })).toHaveAttribute('aria-checked', 'true');
	await themes.getByRole('radio', { name: 'Dark' }).click();
	await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
	await expect(themes.getByRole('radio', { name: 'Dark' })).toHaveAttribute('aria-checked', 'true');
	await themes.getByRole('radio', { name: 'Light' }).click();
	await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
	await page.reload();
	await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
	const again = await openPopup(page);
	await expect(again.getByRole('radio', { name: 'Light' })).toHaveAttribute('aria-checked', 'true');
	await page.emulateMedia({ colorScheme: 'dark' });
	await again.getByRole('radio', { name: 'System' }).click();
	await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
});

test('the badge shows the unread count, and a notification opens its link and is marked read', async ({ page, context, baseURL }) => {
	const api = await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	let unread = 2;
	const reads: unknown[] = [];
	const items = [
		{ id: 5, kind: 'file.review_requested', title: 'Review: 1 Test St', body: 'Anna asks for a review.', link: '/?file=12', created_at: '2026-11-16T10:00:00Z', read_at: null },
		{ id: 4, kind: 'file.comment', title: 'New comment', body: '', link: 'https://evil.example/x', created_at: '2026-11-15T10:00:00Z', read_at: null },
		{ id: 3, kind: 'air.run_done', title: 'Photo review done', body: '', link: '/?file=9', created_at: '2026-11-14T10:00:00Z', read_at: '2026-11-14T11:00:00Z' }
	];
	await context.route('**/api/notifications/read', (route) => {
		const body = route.request().postDataJSON() as { ids?: number[]; all?: boolean };
		reads.push(body);
		unread = body.all ? 0 : unread - (body.ids?.length ?? 0);
		return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ unread_count: unread }) });
	});
	await context.route(/\/api\/notifications(\?.*)?$/, (route) =>
		route.fulfill({ contentType: 'application/json', body: JSON.stringify({ items, unread_count: unread }) })
	);
	await page.goto('/');
	await expect(page.getByTestId('notify-badge')).toHaveText('2');
	let popup = await openPopup(page);
	const list = popup.getByTestId('notify-list');
	await expect(list.getByRole('button')).toHaveCount(3);
	await expect(list).toContainText('Anna asks for a review.');
	await list.getByRole('button', { name: /Review: 1 Test St/ }).click();
	await expect(page).toHaveURL(/\/\?file=12$/);
	expect(reads[0]).toEqual({ ids: [5] });
	await expect(page.getByTestId('notify-badge')).toHaveText('1');
	// A link to an other host opens the map, not the host.
	popup = await openPopup(page);
	await popup.getByRole('button', { name: /New comment/ }).click();
	await expect(page).toHaveURL(new RegExp(`^${baseURL!.replace(/[.]/g, '\\.')}/$`));
	await expect(page.getByTestId('notify-badge')).toHaveCount(0);
	expect(api.posts.filter((p) => p.path === '/api/notifications/read').every((p) => p.csrf !== null)).toBe(true);
});

test('Mark all read clears the badge', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	let unread = 3;
	await context.route('**/api/notifications/read', (route) => {
		unread = 0;
		return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ unread_count: 0 }) });
	});
	await context.route(/\/api\/notifications(\?.*)?$/, (route) =>
		route.fulfill({
			contentType: 'application/json',
			body: JSON.stringify({
				items: [{ id: 1, kind: 'file.comment', title: 'New comment', body: '', link: '/', created_at: '2026-11-16T10:00:00Z', read_at: unread ? null : '2026-11-16T11:00:00Z' }],
				unread_count: unread
			})
		})
	);
	await page.goto('/');
	await expect(page.getByTestId('notify-badge')).toHaveText('3');
	const popup = await openPopup(page);
	await popup.getByRole('button', { name: 'Mark all read' }).click();
	await expect(page.getByTestId('notify-badge')).toHaveCount(0);
	await expect(popup.getByRole('button', { name: 'Mark all read' })).toHaveCount(0);
});

test('E-9: the explorer shows portal URLs as plain text, with no link and no image', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/admin/data');
	await page.getByLabel('Table').selectOption('core.listing');
	const grid = page.getByTestId('explorer-grid');
	await expect(grid.getByRole('cell', { name: PORTAL_PAGE, exact: true })).toBeVisible();
	await expect(grid.getByRole('cell', { name: PORTAL_IMAGE, exact: true })).toBeVisible();
	// A value with HTML text stays text.
	await expect(grid.getByRole('cell', { name: '<img src=x onerror=alert(1)>', exact: true })).toBeVisible();
	expect(await page.locator('img, picture, source, iframe, video, object, embed').count()).toBe(0);
	const portalRefs = await page.evaluate((re) => {
		const rx = new RegExp(re);
		return [...document.querySelectorAll('*')].filter((el) =>
			['href', 'src', 'srcset', 'data', 'poster'].some((a) => rx.test(el.getAttribute(a) ?? ''))
		).length;
	}, PORTAL_HOSTS.source);
	expect(portalRefs).toBe(0);
	expect(await grid.locator('a').count()).toBe(0);
	await noHorizontalScroll(page);
	expect(await cspViolations(page)).toEqual([]);
});

test('admin: the tabs Settings, Data and Jobs, the sessions and the AI cost', async ({ page, context, baseURL }) => {
	const api = await mockApi(context);
	await context.route(AI_ROUTES, (route) => route.fulfill({ contentType: 'application/json', body: AI_BODY }));
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/admin/settings');
	const tabs = page.getByRole('navigation', { name: 'Admin' });
	await expect(tabs.getByRole('link')).toHaveText(['Settings', 'Data', 'Jobs']);
	await expect(tabs.getByRole('link', { name: 'Settings' })).toHaveAttribute('aria-current', 'page');
	await expect(page.getByRole('heading', { name: 'Sessions' })).toBeVisible();
	await expect(page.getByRole('heading', { name: 'Connected devices' })).toBeVisible();
	await expect(page.getByRole('heading', { name: 'Basemap' })).toBeVisible();
	for (const name of ['OAuth Clients', 'Client registration', 'AI Service']) {
		await expect(page.getByRole('heading', { name })).toBeVisible();
	}
	await expect(page.getByTestId('ai-cost-spent')).toHaveText('$12.50 of $100.00');
	// The mail and chat settings are gone.
	await expect(page.getByRole('link', { name: 'Mail for AI' })).toHaveCount(0);
	await expect(page.getByTestId('push-hide-mail')).toHaveCount(0);
	await expect(page.getByRole('heading', { name: 'Theme' })).toHaveCount(0);
	await expect(page.getByText('iPhone')).toBeVisible();
	await page.getByRole('button', { name: 'End' }).click();
	await expect.poll(() => api.posts.map((p) => p.path)).toContain('/api/auth/sessions/8/revoke');
	await noHorizontalScroll(page);
	await tabs.getByRole('link', { name: 'Jobs' }).click();
	await expect(page).toHaveURL(/\/admin\/jobs$/);
	await expect(page.getByTestId('frame-title')).toHaveText('Admin');
	expect(await cspViolations(page)).toEqual([]);
});

test('the Profile page: account, password and TOTP, and the old path opens it', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/admin/profile');
	await expect(page).toHaveURL(/\/profile$/);
	await expect(page.getByTestId('frame-title')).toHaveText('Profile');
	await expect(page.getByText('(owner, admin)')).toBeVisible();
	for (const name of ['Account', 'Password', 'Authenticator (TOTP)']) {
		await expect(page.getByRole('heading', { name })).toBeVisible();
	}
	await expect(page.getByRole('heading', { name: 'OAuth Clients' })).toHaveCount(0);
	await expect(page.getByTestId('totp-status')).toHaveText('Enabled');
	await noHorizontalScroll(page);
});

test('Log out in the popup ends the session and shows the login', async ({ page, context, baseURL }) => {
	const api = await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/');
	const popup = await openPopup(page);
	await popup.getByRole('button', { name: 'Log out' }).click();
	await expect(page.getByRole('button', { name: 'Log in' })).toBeVisible();
	expect(api.posts.map((p) => p.path)).toContain('/api/auth/logout');
});

test('each old Admin path opens the new tab and keeps the query', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	for (const [from, to] of [
		['/more', '/admin/settings'],
		['/settings', '/admin/settings'],
		['/settings/ai', '/admin/settings'],
		['/jobs', '/admin/jobs'],
		['/data', '/admin/data'],
		['/data/review?kind=x', '/admin/data/review?kind=x'],
		['/data/changes', '/admin/data/changes'],
		['/admin', '/admin/settings']
	]) {
		await page.goto(from);
		await expect(page).toHaveURL(new RegExp(to.replace(/[/?]/g, '\\$&') + '$'));
		await expect(page.getByTestId('frame-title')).toHaveText('Admin');
	}
});

test('the old Mail path opens the map, and Plan and Compare are gone', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	for (const from of ['/mail', '/mail/compose', '/mail/abc?account=own']) {
		await page.goto(from);
		await expect(page).toHaveURL(/\/$/);
		await expect(page.getByTestId('profile-button')).toBeVisible();
	}
	for (const from of ['/plan', '/plan/threads', '/compare']) {
		await page.goto(from);
		await expect(page.getByTestId('page-frame')).toBeVisible();
		await expect(page.getByRole('heading', { name: 'Scouting plan' })).toHaveCount(0);
		await expect(page.getByRole('heading', { name: 'Compare' })).toHaveCount(0);
		await page.getByTestId('frame-cancel').click();
		await expect(page).toHaveURL(/\/$/);
	}
});

test('TOTP: the status Enabled, Delete TOTP with password and code, then the setup flow', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await context.route(AI_ROUTES, (route) => route.fulfill({ contentType: 'application/json', body: AI_BODY }));
	const sent: unknown[] = [];
	await context.route('**/api/auth/totp/delete', (route) => {
		const body = route.request().postDataJSON() as { password: string; code: string };
		sent.push({ body, csrf: route.request().headers()['x-csrf-token'] ?? null });
		if (body.code !== '123456') return route.fulfill({ status: 401, contentType: 'application/json', body: JSON.stringify({ detail: 'The TOTP code is not correct.' }) });
		return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ status: 'deleted', user: { ...USER, totp_enrolled: false } }) });
	});
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/profile');
	const section = page.getByTestId('totp-section');
	await expect(section.getByTestId('totp-status')).toHaveText('Enabled');
	// One authenticator app at a time: no setup flow while TOTP is enabled.
	await expect(section.getByRole('heading', { name: 'Set up authenticator app' })).toHaveCount(0);
	await section.getByRole('button', { name: 'Delete TOTP' }).click();
	const dialog = page.getByRole('dialog', { name: 'Delete TOTP' });
	await dialog.getByLabel('Current password').fill('test-password-1');
	await dialog.getByLabel('Current TOTP code').fill('000000');
	await dialog.getByRole('button', { name: 'Delete TOTP' }).click();
	await expect(dialog.getByRole('alert')).toHaveText('The TOTP code is not correct.');
	await expect(section.getByTestId('totp-status')).toHaveText('Enabled');
	await dialog.getByLabel('Current TOTP code').fill('123456');
	await dialog.getByRole('button', { name: 'Delete TOTP' }).click();
	await expect(dialog).toHaveCount(0);
	expect(sent[1]).toMatchObject({ body: { password: 'test-password-1', code: '123456' } });
	expect((sent[1] as { csrf: string | null }).csrf).not.toBeNull();
	// The section shows the setup flow now.
	await expect(section.getByTestId('totp-status')).toHaveText('Not set up');
	await expect(section.getByRole('heading', { name: 'Set up authenticator app' })).toBeVisible();
	await expect(section.getByRole('button', { name: 'Start the setup' })).toBeVisible();
	await expect(section.getByRole('button', { name: 'Delete TOTP' })).toHaveCount(0);
	await noHorizontalScroll(page);
});

test('a 401 from the API shows the login view', async ({ page, context, baseURL }) => {
	await mockApi(context, { signedIn: false });
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/admin/data');
	await expect(page.getByRole('button', { name: 'Log in' })).toBeVisible();
	await expect(page.getByTestId('profile-button')).toHaveCount(0);
	await expect(page.getByTestId('page-frame')).toHaveCount(0);
});
