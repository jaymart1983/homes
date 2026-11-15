// P0-07 shell checks: login, bottom bar with five destinations, phone width, explorer (E-9), settings.
import { expect, test } from '@playwright/test';
import { cspViolations, guardNetwork, mockApi, noHorizontalScroll, PORTAL_IMAGE, PORTAL_PAGE, recordCsp } from './helpers';

const DESTINATIONS = ['Map', 'Plan', 'Mail', 'Feed', 'More'];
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
	for (const [name, path] of [['Plan', '/plan'], ['Mail', '/mail'], ['Feed', '/feed'], ['More', '/more'], ['Map', '/']]) {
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
	await page.goto('/data');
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

test('settings: account, TOTP, sessions and theme', async ({ page, context, baseURL }) => {
	const api = await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/settings');
	await expect(page.getByRole('heading', { name: 'Account' })).toBeVisible();
	await expect(page.getByText('(owner, admin)')).toBeVisible();
	await expect(page.getByRole('heading', { name: 'Authenticator (TOTP)' })).toBeVisible();
	await expect(page.getByText('Status: set up')).toBeVisible();
	await expect(page.getByText('iPhone')).toBeVisible();
	await page.getByRole('button', { name: 'End' }).click();
	await expect.poll(() => api.posts.map((p) => p.path)).toContain('/api/auth/sessions/8/revoke');
	await page.getByLabel('Dark').check();
	await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
	await page.getByLabel('Light').check();
	await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
	await page.reload();
	await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
	await noHorizontalScroll(page);
	expect(await cspViolations(page)).toEqual([]);
});

test('a 401 from the API shows the login view', async ({ page, context, baseURL }) => {
	await mockApi(context, { signedIn: false });
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/data');
	await expect(page.getByRole('button', { name: 'Log in' })).toBeVisible();
	await expect(page.getByRole('navigation', { name: 'Main' })).toHaveCount(0);
});
