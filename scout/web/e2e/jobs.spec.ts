// L12 Jobs page checks: the usage panel shows credits today, credits this month, the forecast with the
// floodInfo part, the cost in USD, the balance and the key presence (last 4 characters). The enable switch
// sends the change with the CSRF header and shows the server state. A member cannot switch.
// The tests answer each /api/ request. No request leaves the test server.
import { expect, test, type BrowserContext, type Route } from '@playwright/test';
import { cspViolations, guardNetwork, mockApi, noHorizontalScroll, recordCsp, USER } from './helpers';

function redfin(enabled: boolean) {
	return {
		key: 'realtyapi-redfin',
		name: 'RealtyAPI, Redfin endpoints',
		enabled,
		paused: false,
		paused_until: null,
		pause_reason: enabled ? null : 'Turned off on the Jobs page by user 1.',
		block_count: 0,
		paid: true,
		enable_refusal: null,
		billing: {
			mode: 'credits',
			credit_price_usd: 0.005,
			plan_fee_usd: null,
			plan_included: null,
			overage_price_usd: null,
			monthly_cap_usd: null,
			budget_phase: 'first_load',
			alert_target_credits: 4000
		},
		usage: {
			day: '2026-11-14',
			month: '2026-11-01',
			requests_today: 120,
			credits_today: 123,
			refused_today: 1,
			requests_month: 1400,
			credits_month: 1420,
			spend_month_usd: 7.1,
			monthly_credit_cap: 10000,
			daily_credit_limit: 1500,
			cap_source: 'code_ceiling',
			settings_error: null
		},
		forecast: {
			credits: 3123,
			listing_credits: 2923,
			flood_info_credits: 200,
			flood_info_used: 20,
			flood_info_included: true,
			flood_info_cap: 200,
			remaining_credits: 1703,
			spend_usd: 15.62,
			day_of_month: 14,
			days_in_month: 30,
			over_cap: false,
			plan_low: 2190,
			plan_high: 3080
		},
		balance: { credits: 1500, at: '2026-11-14T11:00:00Z', runway_days: 12.5, purchase_need: 203 },
		key_file: { state: 'present', present: true, last4: 'WXyz', checked_at: '2026-11-14T11:00:00Z' },
		events: [{ at: '2026-11-13T09:00:00Z', kind: 'pause', reason_code: 'rate_limit', status_code: 429, paused_until: '2026-11-13T10:00:00Z' }]
	};
}

const WEB_PUSH = {
	...redfin(false),
	key: 'web-push',
	name: 'Web Push services',
	paid: false,
	pause_reason: null,
	billing: { ...redfin(false).billing, mode: 'free', credit_price_usd: null },
	key_file: null,
	events: []
};

async function jobsApi(ctx: BrowserContext, opts: { refuse?: boolean } = {}) {
	const state = { enabled: false, posts: [] as { body: unknown; csrf: string | null }[] };
	// Playwright checks the last route first. This route answers before the routes of mockApi.
	await ctx.route(/\/api\/jobs\//, async (route: Route) => {
		const req = route.request();
		const path = new URL(req.url()).pathname;
		const json = (status: number, body: unknown) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
		if (path === '/api/jobs/usage') {
			return json(200, { global_pause: true, timezone: 'America/Denver', day: '2026-11-14', providers: [redfin(state.enabled), WEB_PUSH] });
		}
		if (path === '/api/jobs/providers/realtyapi-redfin/enabled' && req.method() === 'POST') {
			const body = req.postDataJSON() as { enabled: boolean };
			state.posts.push({ body, csrf: req.headers()['x-csrf-token'] ?? null });
			if (opts.refuse) return json(409, { detail: 'The provider realtyapi-redfin uses paid credits, but its billing mode is free.' });
			state.enabled = body.enabled;
			return json(200, { provider: redfin(state.enabled) });
		}
		return json(404, { detail: 'No mock for this path.' });
	});
	return state;
}

test.beforeEach(async ({ page }) => {
	await recordCsp(page);
});

test('the usage panel shows the counters, the forecast with floodInfo, the cost, the balance and the key', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await jobsApi(context);
	const net = await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/admin/settings');
	await page.getByRole('navigation', { name: 'Admin' }).getByRole('link', { name: 'Jobs' }).click();
	await expect(page).toHaveURL(/\/admin\/jobs$/);
	const panel = page.getByTestId('provider-realtyapi-redfin');
	await expect(panel.getByTestId('credits-today')).toHaveText('123 credits');
	await expect(panel.getByTestId('credits-month')).toHaveText('1,420 credits');
	await expect(panel.getByTestId('forecast')).toHaveText('3,123 credits');
	await expect(panel.getByTestId('forecast-flood')).toContainText('floodInfo 200 credits');
	await expect(panel.getByTestId('cost')).toHaveText('$7.10 this month');
	await expect(panel.getByTestId('cost-forecast')).toContainText('$15.62');
	await expect(panel.getByTestId('balance')).toHaveText('1,500 credits');
	await expect(panel.getByTestId('key-presence')).toHaveText('Key present, ends in WXyz');
	await expect(panel.getByTestId('purchase-need')).toContainText('203 credits');
	await expect(page.getByTestId('global-pause')).toBeVisible();
	// A free provider shows the request counts only.
	await expect(page.getByTestId('provider-web-push').getByTestId('usage-free')).toBeVisible();
	await expect(page.getByTestId('provider-web-push').getByTestId('key-presence')).toHaveCount(0);
	await noHorizontalScroll(page);
	expect(await page.locator('img').count()).toBe(0);
	expect(net.external).toEqual([]);
	expect(await cspViolations(page)).toEqual([]);
});

test('the enable switch turns the provider on and off with the CSRF header', async ({ page, context, baseURL }) => {
	await mockApi(context);
	const jobs = await jobsApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/admin/jobs');
	const panel = page.getByTestId('provider-realtyapi-redfin');
	const box = panel.getByRole('switch', { name: 'Enabled' });
	await expect(box).not.toBeChecked();
	await expect(panel.getByTestId('provider-state')).toHaveText('Off');
	await box.click();
	await expect(box).toBeChecked();
	await expect(panel.getByTestId('provider-state')).toHaveText('On, but the global pause stops all requests');
	await box.click();
	await expect(box).not.toBeChecked();
	expect(jobs.posts.map((p) => p.body)).toEqual([{ enabled: true }, { enabled: false }]);
	expect(jobs.posts.every((p) => p.csrf !== null)).toBe(true);
});

test('a refused switch shows the reason and stays off', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await jobsApi(context, { refuse: true });
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/admin/jobs');
	const panel = page.getByTestId('provider-realtyapi-redfin');
	const box = panel.getByRole('switch', { name: 'Enabled' });
	await box.click();
	await expect(panel.getByRole('alert')).toContainText('billing mode is free');
	await expect(box).not.toBeChecked();
});

test('a member sees the panel but cannot switch', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await jobsApi(context);
	await context.route(/\/api\/auth\/me$/, (route) =>
		route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ...USER, role: 'member' }) })
	);
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/admin/jobs');
	const panel = page.getByTestId('provider-realtyapi-redfin');
	await expect(panel.getByTestId('forecast')).toHaveText('3,123 credits');
	await expect(panel.getByRole('switch', { name: 'Enabled' })).toBeDisabled();
});
