// M5b browser checks: the mail read screens (design subsystem-mail.md sections 9.1 and M5b).
//
// Acceptance checks:
// 1. The built JavaScript and the browser storage contain no mail API key.
// 2. The mail screens at 390 pixels have no horizontal scroll and 44-pixel controls.
// 3. The folder list shows the Junk count and the Held folder.
// 4. A search in the UI shows the thread in 2 seconds or less.
// Other rules: each mail string is text and never HTML. A portal URL is plain text with no link.
// The shared alerts mailbox has no change control. No GET request changes data.
import { expect, test, type BrowserContext, type Page, type Route } from '@playwright/test';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { cspViolations, expectOnlyAllowedHosts, guardNetwork, mockApi, noHorizontalScroll, recordCsp } from './helpers';
import { folderRows, inboxId, linkSegments, listDate, moveCandidates, moveSource, senderText } from '../src/lib/mail/text';
import type { Mailboxes, Message } from '../src/lib/mail/types';

const BUILD = fileURLToPath(new URL('../build/', import.meta.url));
const HOSTILE = '<img src=x onerror="window.__pwned=1"><script>window.__pwned=1</script>';
const REDFIN_PAGE = 'https://www.redfin.com/UT/Salt-Lake-City/1-Test-St-84101/home/91000001';
const UNIQUE = 'zyxquartz';

function box(id: string, name: string, role: string | null, unread = 0, total = 0) {
	return { id, name, role, parent_id: null, sort_order: 0, total_emails: total, unread_emails: unread, total_threads: total, unread_threads: unread };
}

const OWN_BOXES = [
	box('bIn', 'Inbox', 'inbox', 2, 3),
	box('bDr', 'Drafts', 'drafts'),
	box('bSe', 'Sent Items', 'sent', 0, 4),
	box('bAr', 'Archive', 'archive', 0, 9),
	box('bJu', 'Junk Mail', 'junk', 1, 7),
	box('bHe', 'Held', null, 1, 1),
	box('bHo', 'House', null, 0, 2),
	box('bTr', 'Deleted Items', 'trash', 0, 5)
];

function mailboxes(ownBoxes = OWN_BOXES) {
	return {
		own: { address: 'owner@scoutguide.net', read_only: false, mailboxes: ownBoxes },
		alerts: { address: 'alerts@scoutguide.net', read_only: true, mailboxes: [box('aIn', 'Inbox', 'inbox', 4, 12)] }
	};
}

function row(id: string, over: Record<string, unknown> = {}) {
	return {
		thread_id: id,
		email_id: `e-${id}`,
		subject: `Subject ${id}`,
		from: [{ name: 'Ana Agent', email: 'ana@example.org' }],
		preview: `Preview of ${id}`,
		received_at: '2026-11-14T15:30:00Z',
		unread: false,
		flagged: false,
		message_count: 1,
		has_attachment: false,
		...over
	};
}

const INBOX_ROWS = [
	row('t1', { unread: true, message_count: 2, has_attachment: true }),
	row('t2', { subject: HOSTILE, from: [{ name: HOSTILE, email: 'bad@example.org' }], preview: HOSTILE, flagged: true }),
	row('t3', { subject: null, from: [], preview: null })
];

function message(id: string, over: Record<string, unknown> = {}) {
	return {
		id,
		thread_id: 't1',
		mailbox_ids: ['bIn'],
		mailbox_roles: ['inbox'],
		unread: true,
		flagged: false,
		from: [{ name: 'Ana Agent', email: 'ana@example.org' }],
		to: [{ name: null, email: 'owner@scoutguide.net' }],
		cc: [],
		reply_to: [],
		subject: 'Subject t1',
		sent_at: '2026-11-14T15:29:00Z',
		received_at: '2026-11-14T15:30:00Z',
		message_id: ['<m1@example.org>'],
		in_reply_to: [],
		preview: 'Preview',
		body_text: 'Hello.',
		body_truncated: false,
		has_html: false,
		attachments: [],
		...over
	};
}

const THREAD_T1 = {
	account: 'own',
	thread_id: 't1',
	read_only: false,
	messages: [
		message('m1', {
			unread: false,
			body_text: `See https://example.org/tour?id=7. The page is ${REDFIN_PAGE} now.\n${HOSTILE}\njavascript:alert(1) and https://user:pw@example.net/x`
		}),
		message('m2', {
			from: [{ name: HOSTILE, email: 'bad@example.org' }],
			subject: HOSTILE,
			message_id: [HOSTILE],
			body_text: null,
			has_html: true,
			attachments: [{ part_id: '2', name: 'plan <b>.pdf', type: 'application/pdf', size: 204800 }]
		})
	]
};

interface MailMock {
	posts: { path: string; query: string; body: unknown; csrf: string | null }[];
	gets: string[];
	boxes: typeof OWN_BOXES;
	searchDelay: number;
}

/** Answer each /api/mail/ request. This route is added after mockApi, so Playwright checks it first. */
async function mockMail(ctx: BrowserContext, over: Partial<MailMock> = {}): Promise<MailMock> {
	const state: MailMock = { posts: [], gets: [], boxes: OWN_BOXES, searchDelay: 0, ...over };
	await ctx.route(/\/api\/mail\//, async (route: Route) => {
		const req = route.request();
		const url = new URL(req.url());
		const path = url.pathname;
		const q = url.searchParams;
		const json = (status: number, body: unknown) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
		if (req.method() === 'POST') {
			state.posts.push({ path, query: url.search, body: req.postDataJSON(), csrf: req.headers()['x-csrf-token'] ?? null });
			if (q.get('account') === 'alerts') return json(403, { detail: 'The shared alerts mailbox is read-only.' });
			if (path.endsWith('/move')) return json(200, { moved: ['m1', 'm2'], mailbox_id: 'bX', role: null });
			return json(200, { updated: ['m1', 'm2'] });
		}
		state.gets.push(path + url.search);
		if (path === '/api/mail/mailboxes') return json(200, mailboxes(state.boxes));
		// The HTML view of work package M6. e2e/mail-html.spec.ts has the checks of this view.
		if (/^\/api\/mail\/messages\/[^/]+\/html$/.test(path)) {
			return json(200, { id: 'm2', html: '<p>HTML body</p>', css: '', truncated: false, images: { shown: false, blocked: 0, proxied: 0, always: false, can_show: true, proxy_origin: null } });
		}
		if (path === '/api/mail/threads') {
			const account = q.get('account') ?? 'own';
			const text = q.get('q');
			if (text) {
				if (state.searchDelay) await new Promise((r) => setTimeout(r, state.searchDelay));
				const hit = text === UNIQUE;
				return json(200, {
					account,
					mailbox_id: q.get('mailbox'),
					query: text,
					position: 0,
					total: hit ? 1 : 0,
					threads: hit
						? [
								row('t9', {
									subject: 'Roof report',
									snippet: [
										{ text: 'The word ', mark: false },
										{ text: UNIQUE, mark: true },
										{ text: ' is in <b>this</b> text.', mark: false }
									],
									subject_marks: []
								})
							]
						: []
				});
			}
			if (account === 'alerts') {
				return json(200, { account, mailbox_id: 'aIn', query: null, position: 0, total: 1, threads: [row('ta', { subject: 'New listing alert' })] });
			}
			const mailbox = q.get('mailbox') ?? 'bIn';
			if (mailbox === 'bAr') {
				// Two pages: 50 rows, then 10 rows.
				const position = Number(q.get('position') ?? 0);
				const n = position === 0 ? 50 : 10;
				const threads = Array.from({ length: n }, (_, i) => row(`a${position + i}`));
				return json(200, { account, mailbox_id: mailbox, query: null, position, total: 60, threads });
			}
			if (mailbox === 'bHe') return json(200, { account, mailbox_id: mailbox, query: null, position: 0, total: 1, threads: [row('th', { subject: 'Held message' })] });
			if (mailbox !== 'bIn') return json(200, { account, mailbox_id: mailbox, query: null, position: 0, total: 0, threads: [] });
			return json(200, { account, mailbox_id: 'bIn', query: null, position: 0, total: 3, threads: INBOX_ROWS });
		}
		if (path === '/api/mail/threads/t1') return json(200, THREAD_T1);
		if (path === '/api/mail/threads/ta') {
			return json(200, { account: 'alerts', thread_id: 'ta', read_only: true, messages: [message('ma', { thread_id: 'ta', mailbox_ids: ['aIn'], subject: 'New listing alert' })] });
		}
		if (path === '/api/mail/threads/tj') {
			return json(200, {
				account: 'own',
				thread_id: 'tj',
				read_only: false,
				messages: [message('mj', { thread_id: 'tj', mailbox_ids: ['bJu'], mailbox_roles: ['junk'], subject: 'Win now', body_text: 'Go to https://example.org/win now.' })]
			});
		}
		// One message in the Inbox and one message in the custom folder "House".
		if (path === '/api/mail/threads/tm') {
			return json(200, {
				account: 'own',
				thread_id: 'tm',
				read_only: false,
				messages: [
					message('mm1', { thread_id: 'tm', unread: false, mailbox_ids: ['bHo'], mailbox_roles: [], subject: 'Mixed' }),
					message('mm2', { thread_id: 'tm', unread: false, subject: 'Mixed' })
				]
			});
		}
		// Each message is in Sent.
		if (path === '/api/mail/threads/ts') {
			return json(200, {
				account: 'own',
				thread_id: 'ts',
				read_only: false,
				messages: [message('ms1', { thread_id: 'ts', unread: false, mailbox_ids: ['bSe'], mailbox_roles: ['sent'], subject: 'Sent only' })]
			});
		}
		return json(404, { detail: 'The thread does not exist in this account.' });
	});
	return state;
}

async function setup(page: Page, context: BrowserContext, baseURL: string, over: Partial<MailMock> = {}) {
	await recordCsp(page);
	await mockApi(context);
	const mail = await mockMail(context, over);
	const net = await guardNetwork(context, baseURL, 'mock');
	return { mail, net };
}

/** Each visible control of the mail screen is 44 pixels or more in each direction. Links in a message text are exempt. */
async function expectTouchTargets(page: Page) {
	const small = await page.evaluate(() => {
		const out: string[] = [];
		for (const el of document.querySelectorAll('main a, main button, main input, main select, main summary')) {
			if (el.closest('[data-mail-text]')) continue;
			const r = el.getBoundingClientRect();
			if (r.width === 0 && r.height === 0) continue;
			if (r.height < 44 || r.width < 44) out.push(`${el.tagName} "${(el.textContent ?? '').trim().slice(0, 30)}" ${Math.round(r.width)}x${Math.round(r.height)}`);
		}
		return out;
	});
	expect(small).toEqual([]);
}

async function expectNoScriptRun(page: Page) {
	expect(await page.evaluate(() => (window as unknown as { __pwned?: number }).__pwned)).toBeUndefined();
	expect(await page.locator('main img, main iframe:not([data-mail-frame][sandbox="allow-popups allow-popups-to-escape-sandbox"]), main script, main object, main embed, main form:not([role="search"])').count()).toBe(0);
}

async function openFolders(page: Page, project: string) {
	if (project === 'phone-390') await page.getByRole('button', { name: /^Folders/ }).click();
}

// ---------------------------------------------------------------- text rules (no browser)

test.describe('mail text rules', () => {
	test('a URL becomes a link only when it is http or https, has no credentials and is not a portal URL', () => {
		const segs = linkSegments(`A https://example.org/a?b=1&c=2. B (http://example.net/x) C ${REDFIN_PAGE} D https://user:pw@example.com/ E javascript:alert(1) F https://photos.zillowstatic.com/p.jpg`);
		const links = segs.filter((s) => s.href).map((s) => s.href);
		expect(links).toEqual(['https://example.org/a?b=1&c=2', 'http://example.net/x']);
		// The text does not change.
		expect(segs.map((s) => s.text).join('')).toContain(REDFIN_PAGE);
		expect(segs.map((s) => s.text).join('')).toContain('javascript:alert(1)');
		// The link text is the URL text. No link shows one address and opens another.
		for (const s of segs) if (s.href) expect(s.text).toBe(s.href);
	});

	test('the link rules refuse each form that is not a plain web address', () => {
		for (const text of [
			'data:text/html,<script>1</script>',
			'file:///etc/passwd',
			'HTTPS://WWW.REDFIN.COM/x',
			'https://www.redfin.com./x',
			'https://sub.cdn-redfin.com/photo/1.jpg',
			'https://xn--80ak6aa92e.com/',
			'https://exa​mple.org/',
			'https://example.org\\@www.zillow.com/',
			'https://127.0.0.1/admin',
			'http://192.168.1.10:8080/',
			'https://[::1]/',
			'http://localhost/x',
			'https://tower.local/',
			'https:///example.org'
		]) {
			expect(linkSegments(text).filter((s) => s.href), text).toEqual([]);
		}
		expect(linkSegments('', true)).toEqual([]);
		// With links off (a Junk message), each URL stays text.
		expect(linkSegments('https://example.org/a', false).filter((s) => s.href)).toEqual([]);
	});

	test('the folder rows follow the design order and always hold Held', () => {
		const rows = folderRows(mailboxes());
		expect(rows.map((r) => `${r.account}:${r.label}`)).toEqual([
			'own:Inbox',
			'own:Drafts',
			'own:Sent',
			'own:Archive',
			'own:Junk',
			'own:Held',
			'own:Trash',
			'own:House',
			'alerts:Alerts'
		]);
		expect(rows.find((r) => r.label === 'Junk')!.count).toBe(7);
		expect(rows.find((r) => r.label === 'Inbox')!.count).toBe(2);
		expect(rows.find((r) => r.label === 'Alerts')!.readOnly).toBe(true);
		const none = folderRows(mailboxes(OWN_BOXES.filter((b) => b.name !== 'Held')));
		const held = none.find((r) => r.label === 'Held')!;
		expect(held.id).toBeNull();
		expect(held.count).toBe(0);
		expect(folderRows(null)).toEqual([]);
	});

	test('the Inbox view moves only the Inbox messages of a thread', () => {
		const msg = (id: string, ids: string[], roles: string[]) => message(id, { mailbox_ids: ids, mailbox_roles: roles }) as unknown as Message;
		const own = { account: 'own' as const, box: null, q: '' };
		expect(inboxId(mailboxes() as unknown as Mailboxes)).toBe('bIn');
		expect(inboxId(null)).toBeNull();
		expect(inboxId(mailboxes(OWN_BOXES.filter((b) => b.role !== 'inbox')) as unknown as Mailboxes)).toBeNull();
		// The Inbox view gives the Inbox ID. Without the ID there is no source, thus no move.
		expect(moveSource(own, 'bIn')).toEqual({ folder: 'bIn' });
		expect(moveSource(own, null)).toBeNull();
		expect(moveSource({ ...own, box: 'bHo' }, null)).toEqual({ folder: 'bHo' });
		expect(moveSource({ ...own, box: 'bHo', q: 'roof' }, 'bIn')).toEqual({ folder: 'bHo' });
		// Only a search of all folders has no source folder.
		expect(moveSource({ ...own, q: 'roof' }, 'bIn')).toEqual({ folder: null });
		expect(moveSource({ account: 'alerts', box: null, q: '' }, 'bIn')).toBeNull();

		const mixed = [msg('a', ['bIn'], ['inbox']), msg('b', ['bHo'], []), msg('c', ['bAr'], ['archive']), msg('d', ['bTr'], ['trash']), msg('e', ['bSe'], ['sent'])];
		const ids = (list: Message[]) => list.map((m) => m.id);
		const inbox = { folder: 'bIn' };
		for (const to of ['archive', 'trash', 'junk'] as const) expect(ids(moveCandidates(mixed, inbox, to))).toEqual(['a']);
		expect(moveCandidates(mixed, inbox, 'inbox')).toEqual([]);
		expect(moveCandidates(mixed, null, 'archive')).toEqual([]);
		// A folder view: a move to the same folder changes no message.
		expect(moveCandidates(mixed, { folder: 'bTr' }, 'trash')).toEqual([]);
		expect(ids(moveCandidates(mixed, { folder: 'bTr' }, 'inbox'))).toEqual(['d']);
		expect(ids(moveCandidates(mixed, { folder: 'bSe' }, 'trash'))).toEqual(['e']);
		// A search: the rule of the backend. Sent, Drafts, Trash and Junk stay. Junk moves only to Trash.
		const search = { folder: null };
		const junk = msg('j', ['bJu'], ['junk']);
		expect(ids(moveCandidates([...mixed, junk], search, 'archive'))).toEqual(['a', 'b']);
		expect(ids(moveCandidates([...mixed, junk], search, 'trash'))).toEqual(['a', 'b', 'c', 'j']);
		expect(ids(moveCandidates([...mixed, junk], search, 'junk'))).toEqual(['a', 'b', 'c']);
		expect(moveCandidates([junk], search, 'inbox')).toEqual([]);
		expect(moveCandidates([msg('e', ['bSe'], ['sent']), msg('f', ['bDr'], ['drafts'])], search, 'trash')).toEqual([]);
	});

	test('sender and date texts are plain text', () => {
		expect(senderText([{ name: 'Ana', email: 'a@example.org' }])).toBe('Ana');
		expect(senderText([{ name: null, email: 'a@example.org' }])).toBe('a@example.org');
		expect(senderText([])).toBe('(no sender)');
		const now = new Date('2026-11-15T12:00:00');
		expect(listDate('2026-11-15T09:05:00', now)).toMatch(/9:05/);
		expect(listDate('2026-11-02T09:05:00', now)).toBe('Nov 2');
		expect(listDate('2025-03-02T09:05:00', now)).toBe('Mar 2, 2025');
		expect(listDate('not a date', now)).toBe('');
		expect(listDate(null, now)).toBe('');
	});
});

// ---------------------------------------------------------------- acceptance check 1

test.describe('no mail key in the browser', () => {
	test('the built JavaScript has no mail key and no JMAP code', () => {
		const files: string[] = [];
		const walk = (dir: string) => {
			for (const name of readdirSync(dir)) {
				const p = join(dir, name);
				if (statSync(p).isDirectory()) {
					if (name !== 'map') walk(p);
				} else if (/\.(js|mjs|html|json|css|webmanifest)$/.test(name)) files.push(p);
			}
		};
		walk(BUILD);
		expect(files.length).toBeGreaterThan(5);
		// The browser talks to /api/mail/ only. It has no JMAP client, no key name and no Authorization header.
		const banned = [/jmap/i, /SCOUT_MAIL/i, /stalwart/i, /mail[_-]?(api[_-]?)?key/i, /secret_name/i, /Bearer\s/, /\bBasic\s+[A-Za-z0-9+/]{8,}/, /api_key_enc/i];
		const hits: string[] = [];
		let mailCode = false;
		for (const f of files) {
			const text = readFileSync(f, 'utf8');
			if (text.includes('/api/mail/')) mailCode = true;
			for (const re of banned) if (re.test(text)) hits.push(`${f.slice(BUILD.length)}: ${re}`);
		}
		expect(hits).toEqual([]);
		// The scan covers the mail screens.
		expect(mailCode).toBe(true);
	});

	test('the mail screens write no mail data to the browser storage', async ({ page, context, baseURL }) => {
		const { mail } = await setup(page, context, baseURL!);
		await page.goto('/mail');
		await expect(page.getByRole('link', { name: /Subject t1/ })).toBeVisible();
		await page.getByRole('link', { name: /Subject t1/ }).click();
		await expect(page.getByRole('heading', { name: 'Subject t1' })).toBeVisible();
		await page.getByRole('link', { name: 'Back' }).click();
		await page.getByRole('searchbox', { name: 'Search mail' }).fill(UNIQUE);
		await page.getByRole('searchbox', { name: 'Search mail' }).press('Enter');
		await expect(page.getByRole('link', { name: /Roof report/ })).toBeVisible();
		const store = await page.evaluate(async () => {
			const dump = (s: Storage) => Object.fromEntries(Object.keys(s).map((k) => [k, s.getItem(k) ?? '']));
			const dbs = 'databases' in indexedDB ? (await indexedDB.databases()).map((d) => d.name ?? '') : [];
			const caches_ = 'caches' in window ? await caches.keys() : [];
			return { local: dump(localStorage), session: dump(sessionStorage), cookie: document.cookie, dbs, caches: caches_ };
		});
		const all = JSON.stringify(store);
		for (const word of ['mail', 'jmap', 'Subject t1', 'ana@example.org', 'scoutguide.net', UNIQUE, 'Bearer', 'api_key']) {
			expect(all.toLowerCase(), word).not.toContain(word.toLowerCase());
		}
		expect(store.dbs).toEqual([]);
		// No request of the mail screens carries an Authorization header. The session cookie is the only credential.
		expect(mail.gets.length).toBeGreaterThan(2);
	});

	test('no mail request has an Authorization header or an account ID', async ({ page, context, baseURL }) => {
		await setup(page, context, baseURL!);
		const bad: string[] = [];
		page.on('request', (req) => {
			const u = new URL(req.url());
			if (!u.pathname.startsWith('/api/mail/')) return;
			if (req.headers()['authorization']) bad.push(`authorization ${u.pathname}`);
			const account = u.searchParams.get('account');
			if (account !== null && account !== 'own' && account !== 'alerts') bad.push(`account ${u.search}`);
			for (const key of u.searchParams.keys()) if (!['account', 'mailbox', 'q', 'position', 'limit'].includes(key)) bad.push(`query ${key}`);
		});
		// A hostile account value in the page URL never reaches the API.
		await page.goto('/mail?a=acc-of-user-b&box=bIn');
		await expect(page.getByRole('link', { name: /Subject t1/ })).toBeVisible();
		await page.goto('/mail/t1?a=acc-of-user-b');
		await expect(page.getByRole('heading', { name: 'Subject t1' })).toBeVisible();
		expect(bad).toEqual([]);
	});
});

// ---------------------------------------------------------------- acceptance checks 2 and 3

test('the folder list shows the Junk count and the Held folder', async ({ page, context, baseURL }, info) => {
	await setup(page, context, baseURL!);
	await page.goto('/mail');
	await openFolders(page, info.project.name);
	const folders = page.getByRole('navigation', { name: 'Folders' });
	await expect(folders.getByRole('link', { name: /^Inbox/ })).toBeVisible();
	const names = await folders.getByRole('link').evaluateAll((els) => els.map((e) => e.getAttribute('data-folder')));
	expect(names).toEqual(['Inbox', 'Drafts', 'Sent', 'Archive', 'Junk', 'Held', 'Trash', 'House', 'Alerts']);
	// Junk shows the count of its threads. Each other folder shows the unread count.
	await expect(folders.getByRole('link', { name: 'Junk, 7 threads' })).toBeVisible();
	await expect(folders.getByRole('link', { name: 'Held, 1 unread' })).toBeVisible();
	await expect(folders.getByRole('link', { name: 'Inbox, 2 unread' })).toBeVisible();
	await expect(folders.getByRole('link', { name: 'Drafts', exact: true })).toBeVisible();
	await expect(folders.getByRole('link', { name: 'Alerts, 4 unread, read-only' })).toBeVisible();
	await expect(folders.getByRole('link', { name: /^Inbox/ })).toHaveAttribute('aria-current', 'page');
	await expectTouchTargets(page);
	await noHorizontalScroll(page);
	// The Held folder opens as a normal folder.
	await folders.getByRole('link', { name: /^Held/ }).click();
	await expect(page).toHaveURL(/\/mail\?box=bHe$/);
	await expect(page.getByRole('link', { name: /Held message/ })).toBeVisible();
	expect(await cspViolations(page)).toEqual([]);
});

test('the Held folder shows before the first held message exists', async ({ page, context, baseURL }, info) => {
	await setup(page, context, baseURL!, { boxes: OWN_BOXES.filter((b) => b.name !== 'Held') });
	await page.goto('/mail');
	await openFolders(page, info.project.name);
	const folders = page.getByRole('navigation', { name: 'Folders' });
	const held = folders.locator('[data-folder="Held"]');
	await expect(held).toBeVisible();
	await expect(held).toHaveAttribute('aria-disabled', 'true');
	expect(await held.getAttribute('href')).toBeNull();
	await expectTouchTargets(page);
});

test('the thread list shows sender, subject, preview and date as text', async ({ page, context, baseURL }) => {
	const { mail, net } = await setup(page, context, baseURL!);
	await page.goto('/mail');
	const list = page.getByRole('list', { name: 'Threads' });
	await expect(list.getByRole('listitem')).toHaveCount(3);
	const first = list.getByRole('listitem').nth(0);
	await expect(first).toContainText('Ana Agent');
	await expect(first).toContainText('Subject t1');
	await expect(first).toContainText('Preview of t1');
	await expect(first).toContainText('Nov 14');
	await expect(first.getByRole('link')).toHaveAccessibleName(/Unread/);
	await expect(first.getByRole('link')).toHaveAccessibleName(/2 messages/);
	await expect(first.getByRole('link')).toHaveAccessibleName(/attachment/);
	// Hostile strings stay text.
	const second = list.getByRole('listitem').nth(1);
	await expect(second).toContainText('<script>window.__pwned=1</script>');
	await expect(second.getByRole('link')).toHaveAccessibleName(/Flagged/);
	// Empty values have a text.
	await expect(list.getByRole('listitem').nth(2)).toContainText('(no subject)');
	await expect(list.getByRole('listitem').nth(2)).toContainText('(no sender)');
	await expectNoScriptRun(page);
	await expectTouchTargets(page);
	await noHorizontalScroll(page);
	// A list view sends no change request.
	expect(mail.posts).toEqual([]);
	expect(await cspViolations(page)).toEqual([]);
	expectOnlyAllowedHosts(net, baseURL!);
});

test('"More" loads the next page of a folder', async ({ page, context, baseURL }) => {
	const { mail } = await setup(page, context, baseURL!);
	await page.goto('/mail?box=bAr');
	const list = page.getByRole('list', { name: 'Threads' });
	await expect(list.getByRole('listitem')).toHaveCount(50);
	await page.getByRole('button', { name: 'More' }).click();
	await expect(list.getByRole('listitem')).toHaveCount(60);
	await expect(page.getByRole('button', { name: 'More' })).toHaveCount(0);
	expect(mail.gets.some((g) => g.includes('position=50'))).toBe(true);
	await expectTouchTargets(page);
	await noHorizontalScroll(page);
});

test('an empty folder and a server error show a short text', async ({ page, context, baseURL }) => {
	await setup(page, context, baseURL!);
	await page.goto('/mail?box=bDr');
	await expect(page.getByText('No mail here.')).toBeVisible();
	await context.route(/\/api\/mail\/threads(\?|$)/, (route) => route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ detail: 'The mail server is not available.' }) }));
	await page.getByRole('button', { name: 'Refresh' }).click();
	await expect(page.getByRole('alert')).toHaveText('The mail server is not available.');
	await expectTouchTargets(page);
});

test('a user with no mail account sees a short text and no folder', async ({ page, context, baseURL }) => {
	await setup(page, context, baseURL!);
	await context.route(/\/api\/mail\//, (route) => route.fulfill({ status: 404, contentType: 'application/json', body: JSON.stringify({ detail: 'No mail account is linked to this user.' }) }));
	await page.goto('/mail');
	await expect(page.getByRole('alert')).toHaveText('No mail account is linked to this user.');
	await noHorizontalScroll(page);
});

// ---------------------------------------------------------------- acceptance check 4

test('a search shows the thread in 2 seconds or less', async ({ page, context, baseURL }) => {
	// The mock API waits 300 ms. The M5a check allows 2 seconds for the API. The UI adds no visible delay.
	const { mail } = await setup(page, context, baseURL!, { searchDelay: 300 });
	await page.goto('/mail');
	await expect(page.getByRole('link', { name: /Subject t1/ })).toBeVisible();
	const search = page.getByRole('searchbox', { name: 'Search mail' });
	await search.fill(UNIQUE);
	const start = Date.now();
	await search.press('Enter');
	const hit = page.getByRole('link', { name: /Roof report/ });
	await expect(hit).toBeVisible({ timeout: 2000 });
	const elapsed = Date.now() - start;
	expect(elapsed).toBeLessThanOrEqual(2000);
	// The UI adds 500 ms or less to the API time.
	expect(elapsed).toBeLessThanOrEqual(300 + 500);
	// The search covers each folder of the own mailbox. The URL holds the search text.
	await expect(page).toHaveURL(new RegExp(`/mail\\?q=${UNIQUE}$`));
	const call = mail.gets.find((g) => g.includes(`q=${UNIQUE}`))!;
	expect(call).not.toContain('mailbox=');
	// The hit is marked. The snippet is text.
	await expect(hit.locator('mark')).toHaveText(UNIQUE);
	await expect(hit).toContainText('is in <b>this</b> text.');
	await expectNoScriptRun(page);
	await expectTouchTargets(page);
	await noHorizontalScroll(page);
	// A search with no hit.
	await search.fill('nothing');
	await search.press('Enter');
	await expect(page.getByText('No mail found.')).toBeVisible();
	// "Clear" goes back to the folder.
	await page.getByRole('button', { name: 'Clear search' }).click();
	await expect(page.getByRole('link', { name: /Subject t1/ })).toBeVisible();
	await expect(page).toHaveURL(/\/mail$/);
});

test('a slow answer of an old search does not replace the new list', async ({ page, context, baseURL }) => {
	await setup(page, context, baseURL!, { searchDelay: 800 });
	await page.goto('/mail');
	const search = page.getByRole('searchbox', { name: 'Search mail' });
	await search.fill(UNIQUE);
	await search.press('Enter');
	await page.getByRole('button', { name: 'Clear search' }).click();
	await expect(page.getByRole('link', { name: /Subject t1/ })).toBeVisible();
	await page.waitForTimeout(1200);
	await expect(page.getByRole('link', { name: /Subject t1/ })).toBeVisible();
	await expect(page.getByRole('link', { name: /Roof report/ })).toHaveCount(0);
});

// ---------------------------------------------------------------- thread view

test('the thread view shows each message as text and marks the thread as read', async ({ page, context, baseURL }) => {
	const { mail, net } = await setup(page, context, baseURL!);
	await page.goto('/mail');
	await page.getByRole('link', { name: /Subject t1/ }).click();
	await expect(page).toHaveURL(/\/mail\/t1$/);
	await expect(page.getByRole('heading', { name: 'Subject t1' })).toBeVisible();
	const messages = page.getByRole('article');
	await expect(messages).toHaveCount(2);
	// Message 1: plain text with one safe link. The portal URL and the other forms stay text.
	const m1 = messages.nth(0);
	const link = m1.getByRole('link', { name: 'https://example.org/tour?id=7' });
	await expect(link).toHaveAttribute('href', 'https://example.org/tour?id=7');
	await expect(link).toHaveAttribute('target', '_blank');
	await expect(link).toHaveAttribute('rel', 'noopener noreferrer');
	await expect(link).toHaveAttribute('referrerpolicy', 'no-referrer');
	await expect(m1.locator('[data-mail-text] a')).toHaveCount(1);
	await expect(m1).toContainText(REDFIN_PAGE);
	await expect(m1).toContainText('<script>window.__pwned=1</script>');
	await expect(m1).toContainText('javascript:alert(1)');
	// Message 2: hostile header values are text. An HTML-only message shows a short notice.
	const m2 = messages.nth(1);
	await expect(m2).toContainText('<script>window.__pwned=1</script>');
	// An HTML-only message opens the sandboxed frame of work package M6.
	await expect(m2.locator('iframe[data-mail-frame]')).toHaveCount(1);
	await expect(m2).toContainText('plan <b>.pdf');
	await expect(m2).toContainText('200 KB');
	// An attachment opens with a button (work package M6). The page has no attachment link.
	await expect(m2.locator('a')).toHaveCount(0);
	await expectNoScriptRun(page);
	// The thread had an unread message. The view marks it as read with a POST and the CSRF header.
	await expect.poll(() => mail.posts.length).toBe(1);
	expect(mail.posts[0].path).toBe('/api/mail/threads/t1/seen');
	expect(mail.posts[0].body).toEqual({ seen: true });
	expect(mail.posts[0].csrf).not.toBeNull();
	await expectTouchTargets(page);
	await noHorizontalScroll(page);
	expect(await cspViolations(page)).toEqual([]);
	// No page loads a link target. A link opens on a tap only.
	expectOnlyAllowedHosts(net, baseURL!);
});

test('a Junk message shows each URL as text', async ({ page, context, baseURL }) => {
	await setup(page, context, baseURL!);
	await page.goto('/mail/tj?box=bJu');
	const m = page.getByRole('article');
	await expect(m).toContainText('https://example.org/win');
	await expect(m.locator('a')).toHaveCount(0);
	await expect(page.getByRole('button', { name: 'Not junk' })).toBeVisible();
	await expect(page.getByRole('button', { name: 'Junk', exact: true })).toHaveCount(0);
});

test('the thread actions send one change request each', async ({ page, context, baseURL }) => {
	const cases: [string, string, unknown][] = [
		['Archive', '/api/mail/threads/t1/move', { to: 'archive', from_mailbox: 'bIn' }],
		['Delete', '/api/mail/threads/t1/move', { to: 'trash', from_mailbox: 'bIn' }],
		['Junk', '/api/mail/threads/t1/move', { to: 'junk', from_mailbox: 'bIn' }],
		['Unread', '/api/mail/threads/t1/seen', { seen: false }]
	];
	const { mail } = await setup(page, context, baseURL!);
	for (const [name, path, body] of cases) {
		await page.goto('/mail/t1?box=bIn');
		await expect(page.getByRole('heading', { name: 'Subject t1' })).toBeVisible();
		await expect.poll(() => mail.posts.some((p) => p.path.endsWith('/seen') && (p.body as { seen: boolean }).seen)).toBe(true);
		mail.posts.length = 0;
		await page.getByRole('button', { name, exact: true }).click();
		// Each of these actions goes back to the folder.
		await expect(page).toHaveURL(/\/mail\?box=bIn$/);
		expect(mail.posts).toHaveLength(1);
		expect(mail.posts[0].path).toBe(path);
		expect(mail.posts[0].body).toEqual(body);
		expect(mail.posts[0].csrf).not.toBeNull();
		mail.posts.length = 0;
	}
	// Flag: one message, and the view stays open.
	await page.goto('/mail/t1?box=bIn');
	await expect(page.getByRole('heading', { name: 'Subject t1' })).toBeVisible();
	await expect.poll(() => mail.posts.length).toBe(1);
	mail.posts.length = 0;
	const flag = page.getByRole('article').nth(0).getByRole('button', { name: 'Flag' });
	await expect(flag).toHaveAttribute('aria-pressed', 'false');
	await flag.click();
	await expect(flag).toHaveAttribute('aria-pressed', 'true');
	expect(mail.posts).toHaveLength(1);
	expect(mail.posts[0].path).toBe('/api/mail/messages/m1/flags');
	expect(mail.posts[0].body).toEqual({ flagged: true });
	await expect(page).toHaveURL(/\/mail\/t1\?box=bIn$/);
});

test('a failed action shows the error and keeps the thread open', async ({ page, context, baseURL }) => {
	await setup(page, context, baseURL!);
	await page.goto('/mail/t1');
	await expect(page.getByRole('heading', { name: 'Subject t1' })).toBeVisible();
	await context.route(/\/api\/mail\/threads\/t1\/move/, (route) => route.fulfill({ status: 502, contentType: 'application/json', body: JSON.stringify({ detail: 'The mail server returned an error.' }) }));
	await page.getByRole('button', { name: 'Archive' }).click();
	await expect(page.getByRole('alert')).toHaveText('The mail server returned an error.');
	await expect(page).toHaveURL(/\/mail\/t1$/);
	await expect(page.getByRole('article')).toHaveCount(2);
});

test('a move from the Inbox view takes only the Inbox messages of the thread', async ({ page, context, baseURL }) => {
	const { mail } = await setup(page, context, baseURL!);
	for (const [name, to] of [
		['Archive', 'archive'],
		['Delete', 'trash'],
		['Junk', 'junk']
	]) {
		// The page address has no folder. The thread has one Inbox message and one message in a custom folder.
		await page.goto('/mail/tm');
		await expect(page.getByRole('heading', { name: 'Mixed' })).toBeVisible();
		await expect(page.getByRole('article')).toHaveCount(2);
		mail.posts.length = 0;
		await page.getByRole('button', { name, exact: true }).click();
		await expect(page).toHaveURL(/\/mail$/);
		expect(mail.posts).toHaveLength(1);
		expect(mail.posts[0].path).toBe('/api/mail/threads/tm/move');
		expect(mail.posts[0].body).toEqual({ to, from_mailbox: 'bIn' });
	}
});

test('the Inbox view has no move control when the folder list does not load', async ({ page, context, baseURL }) => {
	const { mail } = await setup(page, context, baseURL!);
	await context.route(/\/api\/mail\/mailboxes/, (route) => route.fulfill({ status: 502, contentType: 'application/json', body: JSON.stringify({ detail: 'The mail server returned an error.' }) }));
	await page.goto('/mail/tm');
	await expect(page.getByRole('heading', { name: 'Mixed' })).toBeVisible();
	await expect(page.getByRole('alert')).toHaveText('The folder list did not load.');
	for (const name of ['Archive', 'Delete', 'Junk', 'Not junk']) await expect(page.getByRole('button', { name, exact: true })).toHaveCount(0);
	expect(mail.posts).toEqual([]);
});

test('a search moves the thread with no source folder and shows an error when no message moved', async ({ page, context, baseURL }) => {
	const { mail } = await setup(page, context, baseURL!);
	// A thread with only Sent messages has no move control in a search.
	await page.goto('/mail/ts?q=roof');
	await expect(page.getByRole('heading', { name: 'Sent only' })).toBeVisible();
	await expect(page.getByRole('button', { name: 'Unread', exact: true })).toBeVisible();
	for (const name of ['Archive', 'Delete', 'Junk', 'Not junk']) await expect(page.getByRole('button', { name, exact: true })).toHaveCount(0);
	// In the Sent folder view the same thread can move to Trash.
	await page.goto('/mail/ts?box=bSe');
	await expect(page.getByRole('button', { name: 'Delete', exact: true })).toBeVisible();
	// The backend moved no message. The view stays open and shows the error.
	await context.route(/\/api\/mail\/threads\/tm\/move/, (route) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ moved: [], mailbox_id: 'bAr', role: 'archive' }) }));
	await page.goto('/mail/tm?q=roof');
	await expect(page.getByRole('heading', { name: 'Mixed' })).toBeVisible();
	mail.posts.length = 0;
	const sent = page.waitForRequest((r) => r.url().endsWith('/api/mail/threads/tm/move'));
	await page.getByRole('button', { name: 'Archive', exact: true }).click();
	expect((await sent).postDataJSON()).toEqual({ to: 'archive' });
	await expect(page.getByRole('alert')).toHaveText('No message moved.');
	await expect(page).toHaveURL(/\/mail\/tm\?q=roof$/);
	await expect(page.getByRole('article')).toHaveCount(2);
});

test('the shared alerts mailbox is read-only in the UI', async ({ page, context, baseURL }, info) => {
	const { mail } = await setup(page, context, baseURL!);
	await page.goto('/mail');
	await openFolders(page, info.project.name);
	await page.getByRole('navigation', { name: 'Folders' }).getByRole('link', { name: /^Alerts/ }).click();
	await expect(page).toHaveURL(/\/mail\?a=alerts$/);
	await page.getByRole('link', { name: /New listing alert/ }).click();
	await expect(page).toHaveURL(/\/mail\/ta\?a=alerts$/);
	await expect(page.getByRole('heading', { name: 'New listing alert' })).toBeVisible();
	await expect(page.getByText('Read-only')).toBeVisible();
	for (const name of ['Archive', 'Delete', 'Junk', 'Not junk', 'Unread', 'Flag']) {
		await expect(page.getByRole('button', { name, exact: true })).toHaveCount(0);
	}
	// The message is unread, but the view sends no change request for a read-only mailbox.
	await page.waitForTimeout(300);
	expect(mail.posts).toEqual([]);
	expect(mail.gets.some((g) => g === '/api/mail/threads/ta?account=alerts')).toBe(true);
	await expectTouchTargets(page);
	await noHorizontalScroll(page);
});

test('a thread ID that is not valid or not known shows "not found" and sends no bad request', async ({ page, context, baseURL }) => {
	const { mail } = await setup(page, context, baseURL!);
	await page.goto('/mail/nope');
	await expect(page.getByRole('alert')).toHaveText('The thread does not exist in this account.');
	const before = mail.gets.length;
	await page.goto('/mail/' + encodeURIComponent('a b/../x'));
	await expect(page.getByRole('alert')).toBeVisible();
	expect(mail.gets.slice(before).filter((g) => g.startsWith('/api/mail/threads/'))).toEqual([]);
	expect(mail.posts).toEqual([]);
});
