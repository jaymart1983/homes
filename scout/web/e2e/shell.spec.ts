// P0-07 shell checks: login, bottom bar with five destinations, phone width, explorer (E-9), settings.
import { expect, test } from '@playwright/test';
import { cspViolations, guardNetwork, mockApi, noHorizontalScroll, PORTAL_IMAGE, PORTAL_PAGE, recordCsp, USER } from './helpers';

const DESTINATIONS = ['Map', 'Plan', 'Mail', 'Feed', 'Admin'];
const PORTAL_HOSTS = /redfin\.com|zillow\.com|zillowstatic\.com|realtor\.com|homes\.com|cdn-redfin\.com/;

test.beforeEach(async ({ page }) => {
	await recordCsp(page);
});

test('login with password and TOTP, then the app shows the five destinations', async ({ page, context, baseURL }, info) => {
	const api = await mockApi(context, { signedIn: false });
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/');
	await page.getByLabel('User name').fill('owner');
	await page.getByLabel('Password').fill('a test password');
	await page.getByRole('button', { name: 'Log in' }).click();
	await page.getByLabel('Code from the authenticator app').fill('123456');
	await page.getByRole('button', { name: 'Continue' }).click();
	const nav = page.getByRole('navigation', { name: 'Main' });
	for (const name of DESTINATIONS) await expect(nav.getByRole('link', { name })).toBeVisible();
	// The CSRF header goes with each change request after the login step.
	expect(api.posts.find((p) => p.path === '/api/auth/totp')).toBeTruthy();
	const navBox = await nav.boundingBox();
	const vp = page.viewportSize()!;
	if (info.project.name === 'phone-390') {
		// Bottom bar on a phone.
		expect(Math.round(navBox!.y + navBox!.height)).toBe(vp.height);
		expect(navBox!.width).toBe(vp.width);
	} else {
		// Left rail on a desktop.
		expect(navBox!.x).toBe(0);
		expect(navBox!.height).toBe(vp.height);
	}
	for (const name of DESTINATIONS) {
		const b = await nav.getByRole('link', { name }).boundingBox();
		expect(b!.height).toBeGreaterThanOrEqual(44);
		expect(b!.width).toBeGreaterThanOrEqual(44);
	}
	await noHorizontalScroll(page);
	expect(await cspViolations(page)).toEqual([]);
});

test('each destination opens with no horizontal scroll and no image', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/');
	const nav = page.getByRole('navigation', { name: 'Main' });
	for (const [name, path] of [['Plan', '/plan'], ['Mail', '/mail'], ['Feed', '/feed'], ['Admin', '/admin/settings'], ['Map', '/']]) {
		await nav.getByRole('link', { name }).click();
		await expect(page).toHaveURL(new RegExp(`${path}$`));
		await expect(nav.getByRole('link', { name })).toHaveAttribute('aria-current', 'page');
		await noHorizontalScroll(page);
		expect(await page.locator('img').count()).toBe(0);
	}
	expect(await cspViolations(page)).toEqual([]);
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

test('admin: the tabs, the profile, the sessions and the theme button', async ({ page, context, baseURL }) => {
	const api = await mockApi(context);
	await context.route(/\/api\/ai\//, (route) =>
		route.fulfill({ contentType: 'application/json', body: JSON.stringify({ connections: [], clients: [], register_window: null, on: false, open_until: null, minutes: 15, pending: [] }) })
	);
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/');
	const nav = page.getByRole('navigation', { name: 'Main' });
	// Admin opens on the Settings tab.
	await nav.getByRole('link', { name: 'Admin' }).click();
	await expect(page).toHaveURL(/\/admin\/settings$/);
	const tabs = page.getByRole('navigation', { name: 'Admin' });
	await expect(tabs.getByRole('link')).toHaveText(['Settings', 'Data', 'Jobs', 'Profile']);
	await expect(tabs.getByRole('link', { name: 'Settings' })).toHaveAttribute('aria-current', 'page');
	await expect(page.getByRole('heading', { name: 'Sessions' })).toBeVisible();
	await expect(page.getByRole('heading', { name: 'Connected devices' })).toBeVisible();
	await expect(page.getByRole('heading', { name: 'Basemap' })).toBeVisible();
	for (const name of ['OAuth Clients', 'Client registration', 'AI Service']) {
		await expect(page.getByRole('heading', { name })).toBeVisible();
	}
	await expect(page.getByText('iPhone')).toBeVisible();
	await page.getByRole('button', { name: 'End' }).click();
	await expect.poll(() => api.posts.map((p) => p.path)).toContain('/api/auth/sessions/8/revoke');
	await noHorizontalScroll(page);

	// The Profile tab: account, password and TOTP only.
	await tabs.getByRole('link', { name: 'Profile' }).click();
	await expect(page).toHaveURL(/\/admin\/profile$/);
	await expect(page.getByText('(owner, admin)')).toBeVisible();
	for (const name of ['Account', 'Password', 'Authenticator (TOTP)']) {
		await expect(page.getByRole('heading', { name })).toBeVisible();
	}
	await expect(page.getByRole('heading', { name: 'OAuth Clients' })).toHaveCount(0);
	await expect(page.getByTestId('totp-status')).toHaveText('Enabled');
	await noHorizontalScroll(page);

	// The theme button is in the main navigation. The Settings tab has no theme control.
	await expect(page.getByRole('heading', { name: 'Theme' })).toHaveCount(0);
	await nav.getByRole('button', { name: 'Switch to the dark theme' }).click();
	await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
	await nav.getByRole('button', { name: 'Switch to the light theme' }).click();
	await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
	await page.reload();
	await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
	expect(await cspViolations(page)).toEqual([]);
});

test('the profile button shows the initials and opens Profile settings and Log out', async ({ page, context, baseURL }) => {
	const api = await mockApi(context);
	await context.route(/\/api\/ai\//, (route) =>
		route.fulfill({ contentType: 'application/json', body: JSON.stringify({ connections: [], clients: [], register_window: null, on: false, open_until: null, minutes: 15, pending: [] }) })
	);
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/plan');
	const nav = page.getByRole('navigation', { name: 'Main' });
	await expect(nav.getByTestId('avatar')).toHaveText('OW');
	await nav.getByRole('button', { name: 'Profile' }).click();
	const menu = nav.getByRole('menu', { name: 'Profile' });
	await expect(menu.getByRole('menuitem')).toHaveText(['Profile settings', 'Log out']);
	// The menu stays inside the window.
	const box = await menu.boundingBox();
	const size = page.viewportSize()!;
	expect(box!.x).toBeGreaterThanOrEqual(0);
	expect(box!.y).toBeGreaterThanOrEqual(0);
	expect(box!.x + box!.width).toBeLessThanOrEqual(size.width);
	expect(box!.y + box!.height).toBeLessThanOrEqual(size.height);
	await menu.getByRole('menuitem', { name: 'Profile settings' }).click();
	await expect(page).toHaveURL(/\/admin\/profile$/);
	await expect(menu).toHaveCount(0);
	await nav.getByRole('button', { name: 'Profile' }).click();
	await nav.getByRole('menuitem', { name: 'Log out' }).click();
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
		await expect(page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Admin' })).toHaveAttribute('aria-current', 'page');
	}
});

test('TOTP: the status Enabled, Delete TOTP with password and code, then the setup flow', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await context.route(/\/api\/ai\//, (route) =>
		route.fulfill({ contentType: 'application/json', body: JSON.stringify({ connections: [], clients: [], register_window: null, on: false, open_until: null, minutes: 15, pending: [] }) })
	);
	const sent: unknown[] = [];
	await context.route('**/api/auth/totp/delete', (route) => {
		const body = route.request().postDataJSON() as { password: string; code: string };
		sent.push({ body, csrf: route.request().headers()['x-csrf-token'] ?? null });
		if (body.code !== '123456') return route.fulfill({ status: 401, contentType: 'application/json', body: JSON.stringify({ detail: 'The TOTP code is not correct.' }) });
		return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ status: 'deleted', user: { ...USER, totp_enrolled: false } }) });
	});
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/admin/profile');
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
	await expect(page.getByRole('navigation', { name: 'Main' })).toHaveCount(0);
});
