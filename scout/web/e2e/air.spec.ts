// S3 AiR browser checks (AIR-PLAN section S3, Web tests).
// The tests answer each /api/air/ request. A test EventSource replaces the live event stream.
// AiR is a mascot bubble on the map (owner, 2026-11-18). Each test opens its chat panel first.
import { expect, test, type BrowserContext, type Page, type Route } from '@playwright/test';
import { guardNetwork, mapCenter, mapPadding, mockApi, noHorizontalScroll, samplePadding, waitForMap } from './helpers';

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
	// AiR is a mascot bubble in the lower left corner. A click opens the chat panel.
	await page.getByTestId('air-bubble-button').click();
	await expect(page.getByTestId('air-panel')).toBeVisible();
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

test('the bubble closes and opens the chat, shows the unread dot for a reply, and the mascot thinks while AiR works', async ({ page, context, baseURL }) => {
	await open(page, context, baseURL!);
	const bubble = page.getByTestId('air-bubble-button');
	// The mascot thinks while a reply streams.
	await emit(page, 'message', { message: msg(3, { state: 'streaming', body: '' }) });
	await expect(bubble).toHaveAttribute('data-busy', 'true');
	await expect(bubble.getByTestId('mascot-thinking')).toHaveCount(1);
	// Close the chat. The reply lands while it is closed: the unread dot shows.
	await page.getByTestId('air-close').click();
	await expect(page.getByTestId('air-panel')).toBeHidden();
	await emit(page, 'message', { message: msg(3, { body: 'Done.' }) });
	await expect(bubble).toHaveAttribute('data-busy', 'false');
	await expect(bubble.getByTestId('mascot-unread')).toHaveCount(1);
	await bubble.click();
	await expect(page.getByTestId('air-panel')).toBeVisible();
	await expect(bubble.getByTestId('mascot-unread')).toHaveCount(0);
});

test('the map keeps its center point while the AiR chat opens and closes, with an eased move', async ({ page, context, baseURL }) => {
	test.skip(test.info().project.name === 'phone-375', 'The phone chat covers the bottom edge. The desktop test covers the move.');
	await open(page, context, baseURL!);
	await waitForMap(page);
	await page.getByTestId('air-close').click();
	await expect.poll(() => mapPadding(page)).toMatchObject({ left: 0 });
	const before = await mapCenter(page);
	const seen = samplePadding(page, 'left', 1100);
	await page.getByTestId('air-bubble-button').click();
	const lefts = await seen;
	await expect.poll(() => mapPadding(page)).toMatchObject({ left: 398 });
	// No jump: the padding passes through values between the start and the end.
	expect(lefts.some((v) => v > 20 && v < 378)).toBe(true);
	const after = await mapCenter(page);
	expect(Math.abs(after[0] - before[0])).toBeLessThan(1e-6);
	expect(Math.abs(after[1] - before[1])).toBeLessThan(1e-6);
	// A click on an empty part of the map closes the chat. The padding goes back.
	await page.mouse.click(700, 500);
	await expect(page.getByTestId('air-panel')).toBeHidden();
	await expect.poll(() => mapPadding(page)).toMatchObject({ left: 0 });
});

/** The ids of the listing dots that the map draws, and the listing ids of the AiR scope in view. */
async function dotIds(page: Page): Promise<number[]> {
	return page.evaluate(() => {
		const m = (window as unknown as { __scoutMap: { map: { queryRenderedFeatures(o: unknown): { properties: { id: number } }[] } } }).__scoutMap.map;
		return [...new Set(m.queryRenderedFeatures({ layers: ['listings-dots'] }).map((f) => Number(f.properties.id)))].sort();
	});
}

async function scopeIds(page: Page): Promise<number[]> {
	return page.evaluate(() => {
		const s = (window as unknown as { __scoutScope: { snapshot(): { visible_listing_ids: number[] } } }).__scoutScope.snapshot();
		return [...s.visible_listing_ids].sort();
	});
}

async function jumpTo(page: Page, center: [number, number], zoom: number) {
	await page.evaluate(([c, z]) => (window as unknown as { __scoutMap: { map: { jumpTo(o: unknown): void } } }).__scoutMap.map.jumpTo({ center: c, zoom: z }), [center, zoom] as const);
	await waitForMap(page);
}

test('a reply with a map filter shows only its listings and a chip, and × clears it', async ({ page, context, baseURL }) => {
	await open(page, context, baseURL!);
	await waitForMap(page);
	// The filter of the person: listing 2 is out of band and hidden.
	await jumpTo(page, [-111.82, 40.68], 9);
	await expect.poll(() => dotIds(page)).toEqual([1, 3]);
	// Move the map away. AiR filters the map to listings 2 and 3 (list_listings with show_on_map).
	await jumpTo(page, [-104.99, 39.74], 9);
	const actions = [{ kind: 'map', label: 'Big lots', ids: [2, 3], total: 2 }];
	await emit(page, 'message', { message: msg(3, { body: 'Two homes are on the map.', actions }) });
	const chip = page.getByTestId('ai-map-chip');
	await expect(chip).toContainText('AiR: Big lots · 2');
	// The map entry is no quick-reply button.
	await expect(page.getByTestId('air-action')).toHaveCount(0);
	// The map fits to the two listings. Listing 1 stays hidden.
	await expect.poll(() => scopeIds(page)).toEqual([2, 3]);
	await jumpTo(page, [-111.82, 40.68], 9);
	await expect.poll(() => dotIds(page)).toEqual([2, 3]);
	// × shows the listings of the person again. The map does not move.
	await expect(page.getByTestId('ai-map-clear')).toHaveAttribute('title', 'Show all listings again');
	await page.getByTestId('ai-map-clear').click();
	await expect(chip).toHaveCount(0);
	await expect.poll(() => dotIds(page)).toEqual([1, 3]);
	// "Show on map" on the reply applies the filter again.
	await page.getByTestId('air-map-show').click();
	await expect(chip).toContainText('AiR: Big lots · 2');
	await expect.poll(() => scopeIds(page)).toEqual([2, 3]);
	await noHorizontalScroll(page);
});
