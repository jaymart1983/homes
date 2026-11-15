// M6 browser checks: HTML mail safety (design subsystem-mail.md sections 9.3, 11 and row M6).
//
// The hostile set (scout/tests/mail/hostile, 30 or more messages) goes through the real backend
// sanitizer (e2e/hostile_dump.py), then through the real web app: DOMPurify and the sandboxed frame.
// Acceptance checks:
// 1. The hostile set gives zero script runs, zero form posts and zero navigations of the Scout page.
//    This includes the raw data explorer and the Jobs page.
// 2. With images blocked, the browser network log has zero requests to a host that is not the Scout host.
// 3. After "Show images", each image request goes to img.scoutguide.net only.
// 4. A styled newsletter renders with its styles and approved images under the CSP.
// The test server sends the production Content Security Policy. No request leaves the test computer.
import { expect, test, type BrowserContext, type Page, type Route } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { guardNetwork, mockApi, noHorizontalScroll } from './helpers';

interface View {
	html: string;
	css: string;
	blocked: number;
	proxied: number;
}
interface Hostile {
	name: string;
	subject: string;
	from: { name: string | null; email: string }[];
	message_id: string[];
	attachments: { part_id: string; name: string | null; type: string; size: number }[];
	views: { blocked: View; shown: View };
}

const WEB = fileURLToPath(new URL('..', import.meta.url));
const DUMP = JSON.parse(
	execFileSync('uv', ['run', '--project', '..', '--locked', 'python', 'e2e/hostile_dump.py'], { cwd: WEB, maxBuffer: 64 * 1024 * 1024 }).toString()
) as { messages: Hostile[]; png: string };
const SET = DUMP.messages;
const PROXY = 'https://img.scoutguide.net';
const CONTENT = 'https://content.scoutguide.net';

const BOX = { id: 'bIn', name: 'Inbox', role: 'inbox', parent_id: null, sort_order: 0, total_emails: 1, unread_emails: 0, total_threads: 1, unread_threads: 0 };

function message(h: Hostile, i: number) {
	return {
		id: `h${i}`,
		thread_id: 't1',
		mailbox_ids: ['bIn'],
		mailbox_roles: ['inbox'],
		unread: false,
		flagged: false,
		from: h.from,
		to: [{ name: null, email: 'owner@scoutguide.net' }],
		cc: [],
		reply_to: [],
		subject: h.subject,
		sent_at: '2026-11-14T10:00:00Z',
		received_at: '2026-11-14T10:00:00Z',
		message_id: h.message_id,
		in_reply_to: [],
		preview: h.subject,
		body_text: null,
		body_truncated: false,
		has_html: true,
		attachments: h.attachments
	};
}

interface Mock {
	posts: string[];
	htmlGets: string[];
	proxy: string[];
	always: boolean;
}

async function mockMail(ctx: BrowserContext, list: Hostile[]): Promise<Mock> {
	const state: Mock = { posts: [], htmlGets: [], proxy: [], always: false };
	await ctx.route(/\/api\/mail\//, async (route: Route) => {
		const req = route.request();
		const url = new URL(req.url());
		const json = (status: number, body: unknown) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
		if (req.method() === 'POST') {
			state.posts.push(url.pathname);
			if (url.pathname.endsWith('/images/always')) {
				state.always = (req.postDataJSON() as { allow: boolean }).allow;
				return json(200, { sender: 'x@example.org', always: state.always });
			}
			if (url.pathname.endsWith('/link')) return json(200, { url: `${CONTENT}/content/tokentokentoken`, inline: false, expires_in: 300 });
			return json(200, { updated: [] });
		}
		if (url.pathname === '/api/mail/mailboxes') return json(200, { own: { address: 'owner@scoutguide.net', read_only: false, mailboxes: [BOX] }, alerts: null });
		if (url.pathname === '/api/mail/threads/t1') return json(200, { account: 'own', thread_id: 't1', read_only: false, messages: list.map(message) });
		const m = /^\/api\/mail\/messages\/h(\d+)\/html$/.exec(url.pathname);
		if (m) {
			state.htmlGets.push(url.pathname + url.search);
			const shown = url.searchParams.get('images') === '1' || state.always;
			const v = list[Number(m[1])].views[shown ? 'shown' : 'blocked'];
			return json(200, {
				id: `h${m[1]}`,
				html: v.html,
				css: v.css,
				truncated: false,
				images: { shown, blocked: v.blocked, proxied: v.proxied, always: state.always, can_show: true, proxy_origin: shown ? PROXY : null }
			});
		}
		return json(404, { detail: 'Not found.' });
	});
	// The image proxy and the content origin are mocks. Each request is recorded.
	await ctx.route(`${PROXY}/**`, (route) => {
		state.proxy.push(route.request().url());
		return route.fulfill({ contentType: 'image/png', body: Buffer.from(DUMP.png, 'base64') });
	});
	return state;
}

/** Record each sign of a script run, a navigation or a blocked load. */
async function watch(page: Page) {
	const seen = { navigations: [] as string[], dialogs: 0, popups: [] as string[], posts: [] as string[] };
	await page.addInitScript(() => {
		const w = window as unknown as { __pwned: string[] };
		w.__pwned = [];
		window.addEventListener('message', (e) => w.__pwned.push(String(e.data)));
	});
	page.on('dialog', (d) => {
		seen.dialogs += 1;
		d.dismiss().catch(() => {});
	});
	page.on('framenavigated', (f) => {
		if (f === page.mainFrame() || !/^about:(srcdoc|blank)$/.test(f.url())) seen.navigations.push(f.url());
	});
	page.on('popup', (p) => seen.popups.push(p.url()));
	page.on('request', (r) => {
		if (r.method() !== 'GET' && !new URL(r.url()).pathname.startsWith('/api/')) seen.posts.push(r.url());
	});
	return seen;
}

async function pwned(page: Page): Promise<string[]> {
	return page.evaluate(() => (window as unknown as { __pwned: string[] }).__pwned);
}

async function openThread(page: Page, count: number) {
	await page.goto('/mail/t1');
	await expect(page.locator('iframe[data-mail-frame]')).toHaveCount(count, { timeout: 30_000 });
	// Give each frame time to parse its document and to try each load.
	await page.waitForLoadState('networkidle');
	await page.waitForTimeout(1500);
}

test('the hostile set has 30 messages or more', () => {
	expect(SET.filter((h) => h.name !== 'newsletter').length).toBeGreaterThanOrEqual(30);
});

test('hostile set, images blocked: no script run, no form post, no navigation, no outside request', async ({ page, context, baseURL }) => {
	await mockApi(context);
	const net = await guardNetwork(context, baseURL!, 'mock');
	const mail = await mockMail(context, SET);
	const seen = await watch(page);
	await openThread(page, SET.length);
	const start = page.url();

	expect(await pwned(page)).toEqual([]);
	expect(seen.dialogs).toBe(0);
	expect(seen.popups).toEqual([]);
	expect(seen.posts).toEqual([]);
	expect(seen.navigations.filter((u) => u !== start)).toEqual([]);
	// Network log: only the Scout host. No image proxy request and no other host.
	expect(net.external).toEqual([]);
	expect(mail.proxy).toEqual([]);
	expect([...net.hosts]).toEqual([new URL(baseURL!).host]);

	// Each frame has the sandbox with no script and no form permission, and holds no active element.
	const frames = page.locator('iframe[data-mail-frame]');
	for (let i = 0; i < SET.length; i++) {
		const frame = frames.nth(i);
		await expect(frame).toHaveAttribute('sandbox', 'allow-popups allow-popups-to-escape-sandbox');
		const doc = (await frame.getAttribute('srcdoc')) ?? '';
		expect(doc, SET[i].name).toContain("default-src 'none'; img-src data:; style-src 'unsafe-inline'; form-action 'none'");
		const body = doc.slice(doc.indexOf('<body>'));
		expect(body, SET[i].name).not.toMatch(/<(script|iframe|form|input|button|object|embed|svg|math|meta|base|link|style)[\s>]/i);
		expect(body, SET[i].name).not.toMatch(/\son[a-z]+\s*=/i);
		expect(body, SET[i].name).not.toMatch(/(src|background|poster|srcset|action)\s*=\s*["']?\s*(https?:)?\/\//i);
		expect(body, SET[i].name).not.toMatch(/javascript:/i);
	}
	// Header values with a script tag show as text.
	const header = page.locator('article').nth(SET.findIndex((h) => h.name.startsWith('23-')));
	await expect(header).toContainText("<script>parent.postMessage('scout-pwned','*')</script>");
	expect(await page.locator('main script, main form, main object, main embed').count()).toBe(0);
	expect(page.url()).toBe(start);
	await noHorizontalScroll(page);
});

test('hostile set, images shown: each image request goes to the image proxy only', async ({ page, context, baseURL }) => {
	await mockApi(context);
	const net = await guardNetwork(context, baseURL!, 'mock');
	const mail = await mockMail(context, SET);
	mail.always = true;
	const seen = await watch(page);
	await openThread(page, SET.length);

	expect(await pwned(page)).toEqual([]);
	expect(seen.dialogs + seen.popups.length + seen.posts.length).toBe(0);
	expect(net.external).toEqual([]);
	expect(mail.proxy.length).toBeGreaterThan(0);
	for (const url of mail.proxy) expect(url).toMatch(/^https:\/\/img\.scoutguide\.net\/m\/[A-Za-z0-9_-]+\?e=\d+&s=[A-Za-z0-9_-]{22}$/);
	expect([...net.hosts].sort()).toEqual([new URL(baseURL!).host, 'img.scoutguide.net'].sort());
});

test('a link in a hostile message opens a new tab and never moves the Scout page', async ({ page, context, baseURL }) => {
	await mockApi(context);
	const net = await guardNetwork(context, baseURL!, 'mock');
	const one = SET.filter((h) => h.name.startsWith('26-'));
	await mockMail(context, one);
	const seen = await watch(page);
	await openThread(page, 1);
	const start = page.url();
	const link = page.frameLocator('iframe[data-mail-frame]').getByRole('link', { name: 'Click' });
	await expect(link).toHaveAttribute('target', '_blank');
	await expect(link).toHaveAttribute('rel', 'noopener noreferrer nofollow');
	const [popup] = await Promise.all([context.waitForEvent('page'), link.click()]);
	await popup.close();
	expect(page.url()).toBe(start);
	expect(seen.navigations.filter((u) => u !== start)).toEqual([]);
	// The only outside request is the tap of the person in the new tab. The test blocks it.
	expect(net.external).toEqual(['https://evil.example/go']);
	expect(await pwned(page)).toEqual([]);
});

test('a message with no safe HTML shows its text part', async ({ page, context, baseURL }) => {
	// The backend refuses HTML with too many levels (404). The page then shows the text part with no frame.
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	const one = SET.slice(0, 1);
	const mail = await mockMail(context, one);
	const json = (status: number, body: unknown) => ({ status, contentType: 'application/json', body: JSON.stringify(body) });
	const thread = { account: 'own', thread_id: 't1', read_only: false, messages: [{ ...message(one[0], 0), body_text: 'Plain text part.' }] };
	await context.route(/\/api\/mail\/threads\/t1$/, (route) => route.fulfill(json(200, thread)));
	await context.route(/\/api\/mail\/messages\/h0\/html/, (route) => {
		mail.htmlGets.push('refused');
		return route.fulfill(json(404, { detail: 'The message has no safe HTML part.' }));
	});
	await page.goto('/mail/t1');
	await expect(page.locator('[data-mail-text]')).toHaveText('Plain text part.');
	await expect(page.locator('iframe[data-mail-frame]')).toHaveCount(0);
	expect(mail.htmlGets).toEqual(['refused']);
});

test('a link text that looks like a different address shows the real host', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await mockMail(context, SET.filter((h) => h.name.startsWith('32-')));
	await openThread(page, 1);
	const frame = page.frameLocator('iframe[data-mail-frame]');
	await expect(frame.locator('a').first()).toHaveText('https://www.mybank.example/login [evil.example]');
	await expect(frame.locator('a').nth(1)).toHaveText('mybank.example [mybank.example.evil.example]');
});

test('a styled newsletter renders with its styles and approved images under the CSP', async ({ page, context, baseURL }) => {
	await mockApi(context);
	const net = await guardNetwork(context, baseURL!, 'mock');
	const mail = await mockMail(context, SET.filter((h) => h.name === 'newsletter'));
	const seen = await watch(page);
	await openThread(page, 1);
	const frame = page.frameLocator('iframe[data-mail-frame]');
	const hero = frame.locator('.hero');
	await expect(hero).toHaveCSS('background-color', 'rgb(17, 51, 85)');
	await expect(hero).toHaveCSS('color', 'rgb(255, 255, 255)');
	await expect(frame.locator('td').first()).toHaveCSS('color', 'rgb(17, 51, 85)');
	await expect(frame.locator('a.btn')).toHaveCSS('background-color', 'rgb(232, 93, 4)');
	// The inline cid image shows. The remote image is hidden and causes no request.
	const loaded = () => frame.locator('img').evaluateAll((imgs) => imgs.map((i) => (i as HTMLImageElement).naturalWidth > 0));
	expect(await loaded()).toEqual([false, true]);
	expect(mail.proxy).toEqual([]);
	await expect(page.getByText('Images are hidden.')).toBeVisible();

	await page.getByRole('button', { name: 'Show images' }).click();
	await expect.poll(() => mail.proxy.length).toBe(1);
	await expect.poll(loaded).toEqual([true, true]);
	expect(mail.htmlGets.at(-1)).toBe('/api/mail/messages/h0/html?images=1');
	await expect(page.locator('iframe[data-mail-frame]')).toHaveAttribute('srcdoc', /img-src data: https:\/\/img\.scoutguide\.net;/);
	expect(net.external).toEqual([]);
	expect(await pwned(page)).toEqual([]);
	expect(seen.dialogs).toBe(0);

	// "Always for this sender" sends one change request with the message ID only.
	await page.reload();
	await page.getByRole('button', { name: 'Always for this sender' }).click();
	await expect.poll(() => mail.posts.filter((p) => p.endsWith('/images/always'))).toEqual(['/api/mail/messages/h0/images/always']);
	await expect(page.getByRole('button', { name: 'Stop for this sender' })).toBeVisible();
});

test('attachments open only from the content origin', async ({ page, context, baseURL }) => {
	await mockApi(context);
	const net = await guardNetwork(context, baseURL!, 'mock');
	const mail = await mockMail(context, SET.filter((h) => h.name.startsWith('38-')));
	const content: string[] = [];
	await context.route(`${CONTENT}/**`, (route) => {
		content.push(route.request().url());
		return route.fulfill({ contentType: 'application/octet-stream', headers: { 'Content-Disposition': 'attachment; filename="a.bin"' }, body: 'x' });
	});
	await openThread(page, 1);
	const start = page.url();
	const files = page.getByRole('list', { name: 'Attachments' }).getByRole('listitem');
	await expect(files).toHaveCount(3);
	// HTML and SVG files have no Open button. The PDF has one. The hostile name is text.
	await expect(files.nth(0).getByRole('button')).toHaveText(['Download']);
	await expect(files.nth(1).getByRole('button')).toHaveText(['Download']);
	await expect(files.nth(2).getByRole('button')).toHaveText(['Open', 'Download']);
	const download = page.waitForEvent('download');
	await files.nth(0).getByRole('button', { name: 'Download' }).click();
	await download;
	expect(mail.posts.filter((p) => p.endsWith('/link')).length).toBe(1);
	expect(content).toEqual([`${CONTENT}/content/tokentokentoken`]);
	expect(page.url()).toBe(start);
	expect(net.external).toEqual([]);
	expect(await page.locator('main a[href*="content"], main img, main object, main embed').count()).toBe(0);
});

test('hostile mail strings are text in the raw data explorer and on the Jobs page', async ({ page, context, baseURL }) => {
	const bad = SET.find((h) => h.name.startsWith('23-'))!;
	const strings = [bad.subject, bad.from[0].name ?? '', bad.message_id[0]];
	await mockApi(context);
	const net = await guardNetwork(context, baseURL!, 'mock');
	await context.route('**/api/explorer/tables/core/listing/rows*', (route) =>
		route.fulfill({
			contentType: 'application/json',
			body: JSON.stringify({ rows: strings.map((s, i) => ({ id: i + 1, address_line: s, source_url: s, raw: { subject: s } })), next_cursor: null, limit: 100 })
		})
	);
	const seen = await watch(page);
	await page.goto('/data');
	await page.getByLabel('Table').selectOption('core.listing');
	const grid = page.getByTestId('explorer-grid');
	for (const s of strings) await expect(grid.getByRole('cell', { name: s, exact: true }).first()).toBeVisible();
	expect(await page.locator('main script, main img, main iframe, main object, main embed').count()).toBe(0);

	// The Jobs page shows provider names and reasons. A mail string in these values stays text.
	const provider = {
		key: 'realtyapi-redfin',
		name: strings[0],
		enabled: false,
		paused: true,
		paused_until: null,
		pause_reason: strings[1],
		block_count: 0,
		paid: true,
		enable_refusal: strings[2],
		billing: { mode: 'credits', credit_price_usd: 0.005, plan_fee_usd: null, plan_included: null, overage_price_usd: null, monthly_cap_usd: null, budget_phase: 'first_load', alert_target_credits: 4000 },
		usage: { day: '2026-11-14', month: '2026-11-01', requests_today: 1, credits_today: 1, refused_today: 0, requests_month: 1, credits_month: 1, spend_month_usd: 0.01, monthly_credit_cap: 10000, daily_credit_limit: 1500, cap_source: 'code_ceiling', settings_error: strings[0] },
		forecast: { credits: 1, listing_credits: 1, flood_info_credits: 0, flood_info_used: 0, flood_info_included: true, flood_info_cap: 200, remaining_credits: 1, spend_usd: 0.01, day_of_month: 14, days_in_month: 30, over_cap: false, plan_low: 1, plan_high: 2 },
		balance: { credits: 1500, at: '2026-11-14T11:00:00Z', runway_days: 12.5, purchase_need: 0 },
		key_file: { state: 'present', present: true, last4: 'WXyz', checked_at: '2026-11-14T11:00:00Z' },
		events: [{ at: '2026-11-13T09:00:00Z', kind: 'pause', reason_code: strings[0], status_code: 429, paused_until: '2026-11-13T10:00:00Z' }]
	};
	await context.route(/\/api\/jobs\//, (route) =>
		route.fulfill({ contentType: 'application/json', body: JSON.stringify({ global_pause: true, timezone: 'America/Denver', day: '2026-11-14', providers: [provider] }) })
	);
	await page.goto('/jobs');
	await expect(page.getByText(strings[0], { exact: true }).first()).toBeVisible();
	expect(await page.locator('main script, main img, main iframe, main object, main embed').count()).toBe(0);
	expect(await pwned(page)).toEqual([]);
	expect(seen.dialogs).toBe(0);
	expect(net.external).toEqual([]);
});
