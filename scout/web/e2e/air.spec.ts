// S3 AiR browser checks (AIR-PLAN section S3, Web tests).
// The tests answer each /api/air/ request. A test EventSource replaces the live event stream.
// The AirDock is part of the layout only after stream S2 merges. Without it, each test skips.
import { expect, test, type BrowserContext, type Page, type Route } from '@playwright/test';
import { guardNetwork, mockApi } from './helpers';

const SPEND = { cap_usd: 100, spent_usd: 12.3, reserved_usd: 0, period_start: '2026-11-01', resets_on: '2026-12-01', paused: false };
const TID = 7;

function msg(id: number, p: Record<string, unknown>) {
	return { id, role: 'air', author_user_id: null, body: '', state: 'done', refs: [], created_at: '2026-11-17T10:00:00Z', ...p };
}

function run(p: Record<string, unknown>) {
	return { id: 31, kind: 'photo_review', task: 'Mountain views', state: 'running', progress: { done: 1, total: 4 }, estimate_usd: 2, spent_usd: 0.3, file_id: null, error: null, ...p };
}

interface AirMock {
	posts: { text: string; scope: Record<string, unknown>; client_id: string }[];
	threadQueries: string[];
}

async function mockAir(ctx: BrowserContext, opts: { cap?: boolean } = {}): Promise<AirMock> {
	const state: AirMock = { posts: [], threadQueries: [] };
	await ctx.route(/\/api\/air\//, async (route: Route) => {
		const url = new URL(route.request().url());
		const path = url.pathname;
		const method = route.request().method();
		const json = (status: number, body: unknown) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
		if (path === '/api/air/thread') {
			state.threadQueries.push(url.search);
			const fileId = url.searchParams.get('file_id');
			return json(200, {
				thread: { id: fileId ? 70 : TID, kind: fileId ? 'file' : 'main', file_id: fileId ? Number(fileId) : null },
				messages: [msg(1, { role: 'air', body: 'Hi. Ask me about homes.' })],
				runs: [],
				spend: SPEND
			});
		}
		if (path === `/api/air/threads/${TID}/messages` && method === 'POST') {
			const body = route.request().postDataJSON();
			state.posts.push(body);
			if (opts.cap) {
				return json(402, {
					error: 'cap_reached',
					spend: { ...SPEND, spent_usd: 100, paused: true },
					message: msg(3, { state: 'cap_reached', body: 'AiR reached the monthly limit of $100. It works again on 2026-12-01.' })
				});
			}
			return json(202, { message: msg(2, { role: 'user', author_user_id: 1, body: body.text }), reply_id: 3 });
		}
		if (path.endsWith('/messages')) return json(200, { messages: [] });
		if (path === '/api/air/runs/31/cancel') return json(200, { run: run({ state: 'cancelled' }) });
		if (path === '/api/air/spend') return json(200, SPEND);
		return json(404, { detail: 'No AiR mock for this path.' });
	});
	return state;
}

/** A test EventSource. window.__airES.emit(name, data) sends one event to the open stream. */
async function fakeEventSource(page: Page) {
	await page.addInitScript(() => {
		type L = (e: { data: string }) => void;
		class FakeES {
			url: string;
			onerror: (() => void) | null = null;
			listeners: Record<string, L[]> = {};
			constructor(url: string) {
				this.url = url;
				(window as unknown as { __airES: unknown }).__airES = this;
				setTimeout(() => this.emit('ready', {}), 0);
			}
			addEventListener(name: string, fn: L) {
				(this.listeners[name] ??= []).push(fn);
			}
			emit(name: string, data: unknown) {
				for (const fn of this.listeners[name] ?? []) fn({ data: JSON.stringify(data) });
			}
			close() {}
		}
		(window as unknown as { EventSource: unknown }).EventSource = FakeES;
	});
}

async function open(page: Page, ctx: BrowserContext, baseURL: string, opts: { cap?: boolean } = {}) {
	await mockApi(ctx);
	await guardNetwork(ctx, baseURL, 'mock');
	const air = await mockAir(ctx, opts);
	await fakeEventSource(page);
	await page.goto('/');
	await page.waitForLoadState('networkidle');
	if ((await page.getByTestId('air-dock').count()) === 0) {
		test.skip(true, 'AirDock is not mounted until S2 merges the shell layout');
	}
	await expect(page.getByTestId('air-thread').first()).toBeVisible();
	await expect(page.locator('[data-testid=air-msg]').first()).toContainText('Ask me about homes');
	return air;
}

async function emit(page: Page, name: string, data: unknown) {
	await page.evaluate(([n, d]) => (window as unknown as { __airES: { emit(n: string, d: unknown): void } }).__airES.emit(n as string, d), [name, data] as const);
}

test('a message carries the map scope and the reply streams in', async ({ page, context, baseURL }) => {
	const air = await open(page, context, baseURL!);
	await page.getByTestId('air-input').fill('Find houses with mountain views in this area');
	await page.getByTestId('air-input').press('Enter');
	await expect.poll(() => air.posts.length).toBe(1);
	const body = air.posts[0];
	expect(body.text).toBe('Find houses with mountain views in this area');
	expect(body.scope).toHaveProperty('bounds');
	expect(body.scope).toHaveProperty('visible_listing_ids');
	expect(body.scope).toHaveProperty('mode');
	expect(typeof body.client_id).toBe('string');
	await expect(page.locator('[data-testid=air-msg][data-role=user]')).toContainText('mountain views');

	await emit(page, 'message', { message: msg(3, { state: 'streaming', body: '' }) });
	await emit(page, 'delta', { reply_id: 3, seq: 0, text: 'I will start a ' });
	await emit(page, 'delta', { reply_id: 3, seq: 1, text: 'photo review.' });
	await expect(page.locator('[data-testid=air-msg][data-state=streaming]')).toContainText('I will start a photo review.');
	await emit(page, 'message', { message: msg(3, { body: 'I started a photo review of [[listing:4]].', refs: [{ type: 'listing', id: 4, label: '4 Peak Rd' }] }) });
	await expect(page.locator('[data-testid=air-msg][data-state=done]').last()).toContainText('4 Peak Rd');
	const link = page.locator('[data-testid=air-msg] [data-chip="listing:4"]');
	await expect(link).toHaveText('4 Peak Rd');
	await expect(link).toHaveCSS('border-style', 'none');
});

test('a cut list shows the two choice buttons, and a click sends the reply', async ({ page, context, baseURL }) => {
	const air = await open(page, context, baseURL!);
	const actions = [
		{ label: 'Quick summary', reply: 'Quick summary' },
		{ label: 'Start a File', reply: 'Start a File with a full review' }
	];
	await emit(page, 'message', { message: msg(3, { body: 'There are 423 listings here. Quick summary, or start a File with a full review?', actions }) });
	const buttons = page.getByTestId('air-action');
	await expect(buttons).toHaveText(['Quick summary', 'Start a File']);
	await buttons.filter({ hasText: 'Start a File' }).click();
	await expect.poll(() => air.posts.length).toBe(1);
	expect(air.posts[0].text).toBe('Start a File with a full review');
});

test('an active run shows in the status line, a finished run as one line', async ({ page, context, baseURL }) => {
	await open(page, context, baseURL!);
	await emit(page, 'run', { run: run({}) });
	await expect(page.getByTestId('air-run-status')).toContainText('1/4');
	await expect(page.getByTestId('air-run')).toHaveCount(0);
	await expect(page.getByTestId('air-run-cancel')).toBeVisible();
	await emit(page, 'run', { run: run({ state: 'done', progress: { done: 4, total: 4 }, file_id: 12 }) });
	await expect(page.getByTestId('air-run')).toHaveAttribute('data-state', 'done');
	await expect(page.getByTestId('air-run-status')).toHaveText('');
	await expect(page.getByTestId('air-run-cancel')).toHaveCount(0);
	await emit(page, 'file', { file_id: 12, title: 'Mountain views' });
	await expect(page.getByTestId('air-file-chip').filter({ hasText: 'Mountain views' })).toBeVisible();
	await page.getByTestId('air-file-chip').filter({ hasText: 'Mountain views' }).click();
});

test('the cap shows the limit text', async ({ page, context, baseURL }) => {
	await open(page, context, baseURL!, { cap: true });
	await page.getByTestId('air-input').fill('One more question');
	await page.getByTestId('air-send').click();
	await expect(page.getByTestId('air-cap')).toHaveText('AiR reached the monthly limit of $100. It works again on 2026-12-01.');
});

test('the spend line shows the cost of the month', async ({ page, context, baseURL }) => {
	await open(page, context, baseURL!);
	await expect(page.getByTestId('air-spend')).toHaveText('$12.30 this month');
});
