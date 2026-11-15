// CH-8 browser checks: the Threads tab of Plan (subsystem-shared-chat.md 7.1, 7.2 and 11 row CH-8).
// With fixtures: streaming text appears in order. Stop stops the stream. Chips open the map. Show on map
// shows the chips. Proposal cards show plain-word arguments. A model image Markdown renders as text.
// A non-allowlisted URL renders as text. "Seen by" updates. Works at 375 px width with no horizontal scroll.
// The tests answer each /api/ request. A test EventSource replaces the event stream of CH-3.
import { expect, test, type BrowserContext, type Page, type Route } from '@playwright/test';
import { argLines, stateLabel, toolLabel } from '../src/lib/chat/cards';
import { chipHref, linkTarget } from '../src/lib/chat/links';
import { parseBlocks, parseInline } from '../src/lib/chat/richtext';
import { addDelta, align, backoffMs, completeMention, hasGap, mentionPrefix, newStream, seenBy, upsert, upsertMark } from '../src/lib/chat/stream';
import { guardNetwork, mockApi, noHorizontalScroll, recordCsp } from './helpers';

const ORIGIN = 'https://app.scoutguide.net';
const TID = 5;
const LISTING = { entity_type: 'listing', entity_id: 11, name: '1234 E Example Ave' };
const AREA = { entity_type: 'area', entity_id: 7, name: 'Millcreek' };
const IMAGE_MD = '![floor plan](https://evil.example/pixel.png?d=secret)';
const BAD_URL = 'https://evil.example/login';
const LONG_WORD = 'x'.repeat(220);

interface Msg {
	message_id: number;
	thread_id: number;
	author_kind: string;
	author_user_id: number | null;
	author: string;
	kind: string;
	body: string;
	hidden: boolean;
	asks_ai: boolean;
	think_harder: boolean;
	reply_to_id: null;
	refs: { entity_type: string; entity_id: number; name: string | null }[];
	proposal: Record<string, unknown> | null;
	proposal_state: string | null;
	job_id: number | null;
	state: string;
	model: string | null;
	client_msg_id: string | null;
	created_at: string;
	edited_at: string | null;
	can_edit: boolean;
}

function msg(id: number, p: Partial<Msg>): Msg {
	const kind = p.author_kind ?? 'person';
	const user = kind === 'person' ? (p.author_user_id ?? 1) : null;
	return {
		message_id: id,
		thread_id: TID,
		author_kind: kind,
		author_user_id: user,
		author: kind === 'ai' ? 'Scout' : kind === 'system' ? 'System' : user === 1 ? 'Owner' : 'Anna',
		kind: 'text',
		body: '',
		hidden: false,
		asks_ai: false,
		think_harder: false,
		reply_to_id: null,
		refs: [],
		proposal: null,
		proposal_state: null,
		job_id: null,
		state: 'done',
		model: kind === 'ai' ? 'claude-sonnet-5-5' : null,
		client_msg_id: null,
		created_at: `2026-11-14T18:0${id % 10}:00Z`,
		edited_at: null,
		can_edit: kind === 'person' && user === 1,
		...p
	};
}

function fixtureMessages(): Msg[] {
	return [
		msg(1, { body: 'What about the Millcreek one? @scout', asks_ai: true }),
		msg(2, {
			author_kind: 'ai',
			body: `The home [[listing:11]] is in [[area:7]]. Not in the refs: [[listing:999]].\n\n- **Price**: 450,000 USD\n- Map: https://www.google.com/maps/search/?api=1&query=Millcreek\n\n${IMAGE_MD}\nSee ${BAD_URL} and [the portal](https://www.redfin.com/UT/home/1). <img src=x onerror=alert(1)>`,
			refs: [LISTING, AREA]
		}),
		msg(3, { author_user_id: 2, body: `Looks good. ${LONG_WORD}` }),
		msg(4, {
			author_kind: 'ai',
			kind: 'proposal',
			body: 'Save this note to the Scouting plan? "Oakwood Elementary is very good" About: Millcreek.',
			refs: [AREA],
			proposal_state: 'open',
			proposal: {
				tool: 'write_note',
				args: { title: 'Oakwood Elementary is very good', body: 'Anna read the school pages.', kind: 'opinion', stance: 'likes', topics: ['schools'], links: [{ type: 'area', id: 7 }], subject_kind: 'school', subject_name: 'Oakwood Elementary', mark: '', mark_type: '', mark_id: 0 },
				buttons: [
					{ id: 'accept', label: 'Save' },
					{ id: 'dismiss', label: 'Not now' }
				]
			}
		}),
		msg(5, {
			author_kind: 'ai',
			kind: 'proposal',
			body: "Start house research for 1234 E Example Ave? It runs in the cloud on Owner's Claude plan.",
			refs: [LISTING],
			proposal_state: 'open',
			proposal: {
				tool: 'start_cloud_job',
				args: { kind: 'house_research', listing_id: 11, search_id: null, reason: 'Anna asked about the roof.' },
				buttons: [
					{ id: 'start', label: 'Start' },
					{ id: 'dismiss', label: 'Not now' }
				]
			}
		})
	];
}

function threadView(messages: Msg[], marks: unknown[], extra: Record<string, unknown> = {}) {
	const last = messages[messages.length - 1];
	return {
		thread_id: TID,
		kind: 'chat',
		title: 'Millcreek homes',
		ai_mode: 'mention',
		subject: AREA,
		created_by: 1,
		created_by_name: 'Owner',
		created_at: '2026-11-14T18:00:00Z',
		last_message_at: last?.created_at ?? null,
		archived: false,
		unread_count: 2,
		last_message: last ? { message_id: last.message_id, author: last.author, author_kind: last.author_kind, kind: last.kind, preview: last.body.slice(0, 140), created_at: last.created_at } : null,
		read_marks: marks,
		...extra
	};
}

interface Chat {
	messages: Msg[];
	marks: { user_id: number; person: string; last_read_id: number; updated_at: string }[];
	streaming: { message_id: number; body: string; next_seq: number }[];
	calls: { method: string; path: string; body: unknown }[];
	threadExtra: Record<string, unknown>;
}

/** Answer the Threads API. The object is the server state. A test changes it. */
async function mockChat(ctx: BrowserContext): Promise<Chat> {
	const chat: Chat = {
		messages: fixtureMessages(),
		marks: [{ user_id: 2, person: 'Anna', last_read_id: 1, updated_at: '2026-11-14T18:01:30Z' }],
		streaming: [],
		calls: [],
		threadExtra: {}
	};
	let nextId = 100;
	await ctx.route(/\/api\/(threads|plan\/(meta|pins)|areas)/, async (route: Route) => {
		const req = route.request();
		const url = new URL(req.url());
		const path = url.pathname;
		const method = req.method();
		const json = (status: number, body: unknown) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
		const readBody = (): Record<string, unknown> | null => {
			try {
				return req.postDataJSON();
			} catch {
				return null;
			}
		};
		const body = readBody();
		if (method !== 'GET') chat.calls.push({ method, path, body });
		const view = () => threadView(chat.messages, chat.marks, chat.threadExtra);
		if (path === '/api/areas') return json(200, { areas: [{ id: 7, slug: 'millcreek', name: 'Millcreek', kind: 'city', region: 'utah' }] });
		if (path === '/api/plan/meta') return json(200, { viewer_id: 1, topics: [{ key: 'schools', label: 'Schools' }], persons: [], clients: [], kinds: [], stances: [], subject_kinds: [] });
		if (path === '/api/plan/pins') return json(201, { status: 'saved', note: { note_id: 900 }, summary_line: 'x' });
		if (path === '/api/threads' && method === 'GET') return json(200, { threads: url.searchParams.get('archived') === 'true' ? [] : [view()], next_cursor: null });
		if (path === '/api/threads' && method === 'POST') return json(201, { thread: { ...view(), thread_id: TID, title: body?.title } });
		if (path === `/api/threads/${TID}` && method === 'GET') return json(200, { thread: view() });
		if (path === `/api/threads/${TID}` && method === 'PATCH') {
			Object.assign(chat.threadExtra, body);
			return json(200, { thread: view() });
		}
		if (path === `/api/threads/${TID}/messages` && method === 'GET') {
			const after = url.searchParams.get('after_id');
			const list = after === null ? chat.messages : chat.messages.filter((m) => m.message_id > Number(after));
			return json(200, { messages: list, has_more: false });
		}
		if (path === `/api/threads/${TID}/messages` && method === 'POST') {
			const text = String(body?.body ?? '');
			const asks = body?.ask_scout === true || /@scout\b/i.test(text);
			const m = msg(nextId++, { body: text, asks_ai: asks, think_harder: body?.think_harder === true, client_msg_id: String(body?.client_msg_id) });
			chat.messages.push(m);
			return json(201, { message: m, duplicate: false, ai_turn: { queued: asks, job_id: asks ? 1 : null, joined: false } });
		}
		if (path === `/api/threads/${TID}/streaming`) return json(200, { thread_id: TID, replies: chat.streaming });
		if (path === `/api/threads/${TID}/chips`)
			return json(200, {
				thread_id: TID,
				has_more: false,
				chips: [
					{ ...LISTING, slug: null, messages: 2, point: { lat: 40.76, lon: -111.88 } },
					{ ...AREA, slug: 'millcreek', messages: 2, point: { lat: 40.69, lon: -111.83 } },
					{ entity_type: 'event', entity_id: 31, name: 'Farmers market', slug: null, messages: 1, point: null }
				]
			});
		if (path === `/api/threads/${TID}/read`) {
			const mark = { user_id: 1, person: 'Owner', last_read_id: Number(body?.last_read_id), updated_at: '2026-11-14T18:09:00Z' };
			chat.marks = [...chat.marks.filter((m) => m.user_id !== 1), mark];
			return json(200, { read: mark });
		}
		const hit = /^\/api\/threads\/5\/messages\/(\d+)\/(stop|card\/accept|card\/dismiss|cloud-job\/start|cloud-job\/dismiss|hide)$/.exec(path);
		if (hit) {
			const m = chat.messages.find((x) => x.message_id === Number(hit[1]));
			if (!m) return json(404, { detail: 'No message.' });
			if (hit[2] === 'stop') {
				m.state = 'stopped';
				chat.streaming = [];
				return json(200, { message: m });
			}
			if (hit[2] === 'hide') {
				m.hidden = true;
				m.body = '';
				return json(200, { message: m });
			}
			m.proposal_state = hit[2].endsWith('dismiss') ? 'dismissed' : 'done';
			return json(200, hit[2].startsWith('card') ? { message: m } : { status: 'queued' });
		}
		return json(404, { detail: 'No Threads mock for this path.' });
	});
	return chat;
}

/** Replace EventSource in the page. window.__sse.emit(name, data, id) sends one event to each open stream. */
async function fakeEvents(page: Page) {
	await page.addInitScript(() => {
		type Fn = (e: { data: string; lastEventId: string }) => void;
		const state = { urls: [] as string[], sources: [] as FakeSource[], emit };
		class FakeSource {
			static CONNECTING = 0;
			static OPEN = 1;
			static CLOSED = 2;
			readyState = 0;
			onopen: (() => void) | null = null;
			onerror: (() => void) | null = null;
			listeners: Record<string, Fn[]> = {};
			constructor(public url: string) {
				state.urls.push(url);
				state.sources.push(this);
				setTimeout(() => {
					if (this.readyState === 2) return;
					this.readyState = 1;
					this.onopen?.();
					this.fire('ready', { heartbeat_s: 30, replayed: 0, thread_id: null }, 1);
				}, 0);
			}
			addEventListener(name: string, fn: Fn) {
				(this.listeners[name] ??= []).push(fn);
			}
			fire(name: string, data: unknown, id?: number) {
				for (const fn of this.listeners[name] ?? []) fn({ data: JSON.stringify(data), lastEventId: id ? String(id) : '' });
			}
			close() {
				this.readyState = 2;
			}
		}
		function emit(name: string, data: unknown, id?: number) {
			for (const s of state.sources) if (s.readyState === 1) s.fire(name, data, id);
		}
		const w = window as unknown as { EventSource: unknown; __sse: unknown };
		w.EventSource = FakeSource;
		w.__sse = state;
	});
}

function emit(page: Page, name: string, data: unknown, id?: number) {
	return page.evaluate(([n, d, i]) => (window as unknown as { __sse: { emit(n: string, d: unknown, i?: number): void } }).__sse.emit(n as string, d, i as number | undefined), [name, data, id] as const);
}

async function open(page: Page, context: BrowserContext, baseURL: string) {
	await mockApi(context);
	// Playwright checks the last route first, so the Threads routes win over the 404 of mockApi.
	const chat = await mockChat(context);
	const net = await guardNetwork(context, baseURL, 'mock');
	await fakeEvents(page);
	return { chat, net };
}

async function openThread(page: Page, context: BrowserContext, baseURL: string) {
	const ctx = await open(page, context, baseURL);
	await page.goto(`/plan/threads/${TID}`);
	await expect(page.getByTestId('message')).toHaveCount(ctx.chat.messages.length);
	return ctx;
}

const item = (page: Page, id: number) => page.locator(`[data-testid="message"][data-message-id="${id}"]`);

test.beforeEach(async ({ page }) => {
	await recordCsp(page);
});

// Rules without a browser ---------------------------------------------------------------------------------

test.describe('rules', () => {
	test('deltas append in order, one time each', () => {
		let buf = newStream();
		buf = addDelta(buf, 1, 'world');
		expect(buf.body).toBe('');
		buf = align(buf, '', 0);
		expect(buf.body).toBe('');
		expect(hasGap(buf)).toBe(true);
		buf = addDelta(buf, 0, 'Hello ');
		expect(buf.body).toBe('Hello world');
		expect(hasGap(buf)).toBe(false);
		buf = addDelta(buf, 1, 'world');
		buf = addDelta(buf, 0, 'Hello ');
		expect(buf.body).toBe('Hello world');
		expect(buf.nextSeq).toBe(2);
	});

	test('a snapshot drops the deltas that its text holds', () => {
		let buf = newStream();
		buf = addDelta(buf, 3, ' three');
		buf = addDelta(buf, 4, ' four');
		buf = addDelta(buf, 6, ' six');
		buf = align(buf, 'zero one two three', 4);
		expect(buf.body).toBe('zero one two three four');
		expect(buf.nextSeq).toBe(5);
		expect(hasGap(buf)).toBe(true);
		// An older snapshot changes nothing.
		expect(align(buf, 'zero', 1)).toBe(buf);
		// A new snapshot fills the gap.
		buf = align(buf, 'zero one two three four five', 6);
		expect(buf.body).toBe('zero one two three four five six');
	});

	test('a model image and an unknown URL stay text', () => {
		const tokens = parseInline(`a ${IMAGE_MD} b ${BAD_URL} c`, ORIGIN);
		expect(tokens).toEqual([{ t: 'text', text: `a ${IMAGE_MD} b ${BAD_URL} c` }]);
		// An image on the app host or on an allowlisted host is text too.
		const own = '![x](https://app.scoutguide.net/l/1) ![y](https://www.google.com/maps/a.png)';
		expect(parseInline(own, ORIGIN)).toEqual([{ t: 'text', text: own }]);
		const md = '[log in](https://evil.example/login)';
		expect(parseInline(md, ORIGIN)).toEqual([{ t: 'text', text: md }]);
	});

	test('the link allowlist', () => {
		expect(linkTarget('https://app.scoutguide.net/l/12?tab=research', ORIGIN)).toEqual({ href: '/l/12?tab=research', internal: true });
		expect(linkTarget('https://www.google.com/maps/search/?api=1&query=x', ORIGIN)?.internal).toBe(false);
		expect(linkTarget('https://maps.app.goo.gl/abc', ORIGIN)).not.toBeNull();
		expect(linkTarget('https://maps.google.com/maps?q=Millcreek', ORIGIN)).toEqual({ href: 'https://maps.google.com/maps?q=Millcreek', internal: false });
		// An internal link of a same-origin URL resolves to the same origin.
		for (const ok of ['https://app.scoutguide.net/', 'https://app.scoutguide.net/plan?note=3#a', 'https://app.scoutguide.net/./l/1']) {
			const target = linkTarget(ok, ORIGIN);
			expect(target?.internal, ok).toBe(true);
			expect(new URL(target!.href, ORIGIN).origin, ok).toBe(ORIGIN);
		}
		// The Markdown link form and the bare URL form of a "//" path stay text.
		for (const text of [
			'[Open the plan](https://app.scoutguide.net//evil.example/login)',
			'Open https://app.scoutguide.net//evil.example/login now',
			'Open https://app.scoutguide.net/\\evil.example now'
		])
			expect(parseInline(text, ORIGIN), text).toEqual([{ t: 'text', text }]);
		for (const bad of [
			'https://www.google.com/search?q=x',
			'https://www.google.com/mapsx',
			'https://www.google.com.evil.example/maps',
			'https://evil.example/www.google.com/maps',
			'https://user@www.google.com/maps',
			'https://www.google.com:8443/maps',
			'http://www.google.com/maps',
			'https://www.redfin.com/UT/home/1',
			'https://photos.zillowstatic.com/fp/a.jpg',
			'https://app.scoutguide.net.evil.example/l/1',
			'https://app.scoutguide.net/api/auth/logout',
			// A path that starts with "//" or "/\" opens another host.
			'https://app.scoutguide.net//evil.example/x',
			'https://app.scoutguide.net//evil.example',
			'https://app.scoutguide.net/\\evil.example',
			'https://app.scoutguide.net/\\/evil.example/login',
			// The Google redirector goes to any site.
			'https://maps.google.com/url?q=https://evil.example',
			'https://maps.google.com/',
			'https://www.google.com/url?q=https://evil.example',
			'javascript:alert(1)',
			'data:text/html,x',
			'not a url'
		])
			expect(linkTarget(bad, ORIGIN), bad).toBeNull();
		// The app host is a link on another origin too (a test server), as an outside link.
		expect(linkTarget('https://app.scoutguide.net/l/12', 'http://127.0.0.1:55471')).toEqual({ href: 'https://app.scoutguide.net/l/12', internal: false });
	});

	test('links, chips, bold and lists become tokens', () => {
		const tokens = parseInline('See https://www.google.com/maps/place/x. **Home [[listing:11]]** `code`', ORIGIN);
		expect(tokens[1]).toEqual({ t: 'link', href: 'https://www.google.com/maps/place/x', text: 'https://www.google.com/maps/place/x', internal: false });
		expect(tokens[2]).toEqual({ t: 'text', text: '. ' });
		expect(tokens[3]).toMatchObject({ t: 'bold', children: [{ t: 'text', text: 'Home ' }, { t: 'chip', type: 'listing', id: 11 }] });
		expect(tokens[5]).toEqual({ t: 'code', text: 'code' });
		const blocks = parseBlocks('# Title\n\nOne\ntwo\n\n- a\n- b\n\n1. x\n2. y\n\n```\n<b>raw</b>\n', ORIGIN);
		expect(blocks.map((b) => b.t)).toEqual(['h', 'p', 'list', 'list', 'pre']);
		expect(blocks[2]).toMatchObject({ ordered: false, items: [[{ t: 'text', text: 'a' }], [{ t: 'text', text: 'b' }]] });
		expect(blocks[3]).toMatchObject({ ordered: true });
		expect(blocks[4]).toEqual({ t: 'pre', text: '<b>raw</b>\n' });
	});

	test('chip targets', () => {
		expect(chipHref('listing', 11)).toBe('/?listing=11');
		expect(chipHref('place', 4)).toBe('/p/4');
		expect(chipHref('event', 31)).toBe('/e/31');
		expect(chipHref('area', 7, 'millcreek')).toBe('/?sel=area:millcreek');
		expect(chipHref('area', 7)).toBeNull();
		expect(chipHref('area', 7, '../x')).toBeNull();
		expect(chipHref('listing', -1)).toBeNull();
	});

	test('card arguments in plain words', () => {
		const [note, job] = fixtureMessages().slice(3);
		expect(toolLabel('write_note')).toBe('Save a note');
		expect(argLines('write_note', note.proposal!.args as Record<string, unknown>, note.refs)).toEqual([
			{ label: 'Title', value: 'Oakwood Elementary is very good' },
			{ label: 'Text', value: 'Anna read the school pages.' },
			{ label: 'Kind', value: 'Opinion' },
			{ label: 'Opinion', value: 'Likes' },
			{ label: 'Topics', value: 'schools' },
			{ label: 'About', value: 'Millcreek' },
			{ label: 'Subject', value: 'school: Oakwood Elementary' }
		]);
		expect(argLines('start_cloud_job', job.proposal!.args as Record<string, unknown>, job.refs)).toEqual([
			{ label: 'Job', value: 'House research' },
			{ label: 'Home', value: '1234 E Example Ave' },
			{ label: 'Reason', value: 'Anna asked about the roof.' }
		]);
		expect(argLines('write_note', { title: '', mark: 'not_for_us', mark_type: 'listing', mark_id: 11 }, [LISTING])).toEqual([{ label: 'Mark', value: 'Not for us on 1234 E Example Ave' }]);
		expect(argLines('start_cloud_job', { kind: 'candidate_scan', search_id: null, reason: '' }, [])).toEqual([
			{ label: 'Job', value: 'Candidate scan' },
			{ label: 'Search', value: 'All AI-screened searches' }
		]);
		// A tool that this build does not know shows each argument.
		expect(argLines('new_tool', { some_key: 'v', n: 0, list: ['a', 'b'] }, [])).toEqual([
			{ label: 'Some key', value: 'v' },
			{ label: 'List', value: 'a, b' }
		]);
		expect(stateLabel('open')).toBeNull();
		expect(stateLabel('dismissed')).toBe('Not now');
	});

	test('seen by, read marks, the mention and the wait', () => {
		const marks = [
			{ user_id: 1, person: 'Owner', last_read_id: 3 },
			{ user_id: 2, person: 'Anna', last_read_id: 2 }
		];
		expect([...seenBy([1, 2, 3], marks, 1)]).toEqual([[2, ['Anna']]]);
		// The mark names a message that the page did not load. The name goes under the last loaded message before it.
		expect([...seenBy([1, 3], marks, 1)]).toEqual([[1, ['Anna']]]);
		expect(seenBy([5], marks, 1).size).toBe(0);
		expect(upsertMark(marks, { user_id: 2, person: 'Anna', last_read_id: 1 })).toBe(marks);
		expect(upsertMark(marks, { user_id: 2, person: 'Anna', last_read_id: 3 }).find((m) => m.user_id === 2)?.last_read_id).toBe(3);
		expect(upsert([{ message_id: 1 }, { message_id: 3 }], { message_id: 2 }).map((m) => m.message_id)).toEqual([1, 2, 3]);
		expect(mentionPrefix('hi @sc', 6)).toBe('@sc');
		expect(mentionPrefix('@', 1)).toBe('@');
		expect(mentionPrefix('me@sc', 5)).toBeNull();
		expect(mentionPrefix('hi @scout', 9)).toBeNull();
		expect(mentionPrefix('hi @anna', 8)).toBeNull();
		expect(completeMention('hi @sc there', 6)).toEqual({ text: 'hi @scout there', caret: 10 });
		expect(backoffMs(0)).toBe(1000);
		expect(backoffMs(20)).toBe(30000);
	});
});

// Thread list -----------------------------------------------------------------------------------------------

test('the Threads tab lists the threads and makes a new thread', async ({ page, context, baseURL }) => {
	const { chat } = await open(page, context, baseURL!);
	await page.goto('/plan/threads');
	const tabs = page.getByRole('navigation', { name: 'Plan' });
	await expect(tabs.getByRole('link', { name: 'Threads' })).toHaveAttribute('aria-current', 'page');
	const row = page.getByTestId('thread-row');
	await expect(row).toHaveCount(1);
	await expect(row).toContainText('Millcreek homes');
	await expect(row.getByTestId('unread')).toHaveText('2');
	await expect(row.getByTestId('thread-subject-chip')).toHaveText('area: Millcreek');
	await expect(row.getByTestId('preview')).toContainText('Scout: Start house research');
	// The list stream names no thread.
	expect(await page.evaluate(() => (window as unknown as { __sse: { urls: string[] } }).__sse.urls)).toEqual(['/api/events']);

	await page.getByTestId('new-thread').click();
	await page.getByTestId('thread-title').fill('Sandy weekend');
	await page.getByTestId('thread-create').click();
	await expect(page).toHaveURL(new RegExp(`/plan/threads/${TID}$`));
	expect(chat.calls[0]).toEqual({ method: 'POST', path: '/api/threads', body: { title: 'Sandy weekend' } });
	// The thread page belongs to the Threads tab.
	await expect(tabs.getByRole('link', { name: 'Threads' })).toHaveAttribute('aria-current', 'page');
	await noHorizontalScroll(page);
});

test('a push link ?thread=<id> opens the thread', async ({ page, context, baseURL }) => {
	await open(page, context, baseURL!);
	await page.goto(`/plan/threads?thread=${TID}`);
	await expect(page).toHaveURL(new RegExp(`/plan/threads/${TID}$`));
	await expect(page.getByTestId('thread-title')).toHaveText('Millcreek homes');
	// A bad id shows the list.
	await page.goto('/plan/threads?thread=abc');
	await expect(page.getByTestId('thread-row')).toHaveCount(1);
});

// Thread view -----------------------------------------------------------------------------------------------

test('messages show the author, and Scout shows the model', async ({ page, context, baseURL }) => {
	await openThread(page, context, baseURL!);
	await expect(page.getByTestId('thread-title')).toHaveText('Millcreek homes');
	await expect(item(page, 1).getByTestId('author')).toHaveText('Owner');
	await expect(item(page, 3).getByTestId('author')).toHaveText('Anna');
	await expect(item(page, 2).getByTestId('author')).toHaveText('Scout');
	await expect(item(page, 2).getByTestId('model')).toHaveText('claude-sonnet-5-5');
	// The stream names the thread, so the app sends the chat.delta events of this thread.
	expect(await page.evaluate(() => (window as unknown as { __sse: { urls: string[] } }).__sse.urls)).toEqual([`/api/events?thread=${TID}`]);
	// Only an own message has Edit and Hide.
	await expect(item(page, 1).getByTestId('edit')).toBeVisible();
	await expect(item(page, 3).getByTestId('edit')).toHaveCount(0);
});

test('streaming text appears in order, and Stop stops the stream', async ({ page, context, baseURL }) => {
	const { chat } = await openThread(page, context, baseURL!);
	const reply = msg(6, { author_kind: 'ai', state: 'streaming', body: '' });
	chat.messages.push(reply);
	chat.streaming = [{ message_id: 6, body: '', next_seq: 0 }];
	await emit(page, 'chat.message', { thread_id: TID, message: reply }, 10);
	await expect(item(page, 6).getByTestId('thinking')).toBeVisible();
	await expect(page.getByTestId('stop')).toBeVisible();

	// The pieces arrive out of order, and one piece arrives two times.
	const delta = (seq: number, text: string) => emit(page, 'chat.delta', { thread_id: TID, message_id: 6, seq, text });
	await delta(1, 'the Millcreek ');
	await delta(0, 'Here is ');
	await expect(item(page, 6).getByTestId('body')).toHaveText('Here is the Millcreek');
	await delta(1, 'the Millcreek ');
	await delta(3, 'now.');
	await delta(2, 'home ');
	await expect(item(page, 6).getByTestId('body')).toHaveText('Here is the Millcreek home now.');
	// A delta of another thread does not show.
	await emit(page, 'chat.delta', { thread_id: 77, message_id: 6, seq: 4, text: 'OTHER' });

	await page.getByTestId('stop').click();
	await expect(item(page, 6).getByTestId('stopped-mark')).toBeVisible();
	await expect(page.getByTestId('stop')).toHaveCount(0);
	expect(chat.calls.filter((c) => c.path.endsWith('/stop'))).toEqual([{ method: 'POST', path: `/api/threads/${TID}/messages/6/stop`, body: null }]);
	// A piece that arrives after the stop does not show. The partial text stays.
	await delta(4, ' MORE TEXT');
	await emit(page, 'chat.message', { thread_id: TID, message: { ...reply, state: 'streaming' } }, 11);
	await expect(item(page, 6).getByTestId('body')).toHaveText('Here is the Millcreek home now.');
	await expect(page.getByTestId('stop')).toHaveCount(0);
	// The worker then writes the final text. chat.done replaces the message.
	await emit(page, 'chat.done', { thread_id: TID, message: { ...reply, state: 'stopped', body: 'Here is the Millcreek home' } }, 12);
	await expect(item(page, 6).getByTestId('body')).toHaveText('Here is the Millcreek home');
});

test('a page that opens in the middle of a reply shows the text one time', async ({ page, context, baseURL }) => {
	const ctx = await open(page, context, baseURL!);
	ctx.chat.messages.push(msg(6, { author_kind: 'ai', state: 'streaming', body: 'Part one. ' }));
	ctx.chat.streaming = [{ message_id: 6, body: 'Part one. Part two. ', next_seq: 2 }];
	await page.goto(`/plan/threads/${TID}`);
	await expect(item(page, 6).getByTestId('body')).toHaveText('Part one. Part two.');
	await emit(page, 'chat.delta', { thread_id: TID, message_id: 6, seq: 1, text: 'Part two. ' });
	await emit(page, 'chat.delta', { thread_id: TID, message_id: 6, seq: 2, text: 'Part three.' });
	await expect(item(page, 6).getByTestId('body')).toHaveText('Part one. Part two. Part three.');
	// The end of the reply closes the stream state. Stop goes away.
	await emit(page, 'chat.done', { thread_id: TID, message: msg(6, { author_kind: 'ai', body: 'Part one. Part two. Part three. End.' }) }, 20);
	await expect(item(page, 6).getByTestId('body')).toHaveText('Part one. Part two. Part three. End.');
	await expect(page.getByTestId('stop')).toHaveCount(0);
});

test('a model image and a non-allowlisted URL render as text', async ({ page, context, baseURL }) => {
	const { net } = await openThread(page, context, baseURL!);
	const body = item(page, 2).getByTestId('body');
	await expect(body).toContainText(IMAGE_MD);
	await expect(body).toContainText(BAD_URL);
	await expect(body).toContainText('[the portal](https://www.redfin.com/UT/home/1)');
	await expect(body).toContainText('<img src=x onerror=alert(1)>');
	await expect(body).toContainText('[[listing:999]]');
	await expect(page.getByTestId('messages').locator('img, iframe, script, video')).toHaveCount(0);
	// Only the allowlisted URL is a link, with the safe attributes. The two chips are app links.
	const outside = body.locator('a[target="_blank"]');
	await expect(outside).toHaveCount(1);
	await expect(outside).toHaveAttribute('href', 'https://www.google.com/maps/search/?api=1&query=Millcreek');
	await expect(outside).toHaveAttribute('rel', 'noopener noreferrer');
	await expect(body.locator('a')).toHaveCount(3);
	await expect(body.locator('strong')).toHaveText('Price');
	// No request left the app for message text.
	expect(net.external).toEqual([]);
});

test('a same-origin URL with a "//" path renders as text', async ({ page, context, baseURL }) => {
	const { chat, net } = await openThread(page, context, baseURL!);
	const origin = new URL(baseURL!).origin;
	const text = `[Open the plan](${origin}//evil.example/login) and ${origin}//evil.example/x and ${origin}/\\evil.example and ${origin}/plan`;
	const reply = msg(6, { author_kind: 'ai', body: text });
	chat.messages.push(reply);
	await emit(page, 'chat.message', { thread_id: TID, message: reply }, 10);
	const body = item(page, 6).getByTestId('body');
	await expect(body).toContainText(`[Open the plan](${origin}//evil.example/login)`);
	await expect(body).toContainText(`${origin}/\\evil.example`);
	// Only the plain app page is a link. It opens in the same tab.
	await expect(body.locator('a')).toHaveCount(1);
	await expect(body.locator('a')).toHaveAttribute('href', '/plan');
	expect(net.external).toEqual([]);
});

test('chips open the map', async ({ page, context, baseURL }) => {
	await openThread(page, context, baseURL!);
	const body = item(page, 2).getByTestId('body');
	await expect(body.locator('[data-chip="listing:11"]')).toContainText('1234 E Example Ave');
	// The area chip gets its slug from the chips route.
	await expect(body.locator('[data-chip="area:7"]')).toHaveAttribute('href', '/?sel=area:millcreek');
	await body.locator('[data-chip="listing:11"]').click();
	await expect(page).toHaveURL(/\/\?listing=11$/);
	await expect(page.locator('.maplibregl-map')).toBeVisible();
});

test('Show on map shows the chips of the thread', async ({ page, context, baseURL }) => {
	await openThread(page, context, baseURL!);
	await page.getByTestId('show-on-map').click();
	const list = page.getByTestId('map-chips');
	await expect(list.getByTestId('chip')).toHaveCount(3);
	await expect(list.locator('[data-chip="listing:11"]')).toHaveAttribute('href', '/?listing=11');
	await expect(list.locator('li[data-on-map="no"]')).toContainText('Farmers market');
	// The map layer draws one point for each chip with a point.
	await expect
		.poll(
			() =>
				page.evaluate(() => {
					const h = (window as unknown as { __scoutThreadMap?: { map: { loaded(): boolean; getLayer(id: string): unknown; queryRenderedFeatures(o: unknown): unknown[] }; layer: string } }).__scoutThreadMap;
					if (!h || !h.map.loaded() || !h.map.getLayer(h.layer)) return -1;
					return h.map.queryRenderedFeatures({ layers: [h.layer] }).length;
				}),
			{ timeout: 30_000 }
		)
		.toBe(2);
	await page.getByTestId('show-on-map').click();
	await expect(page.getByTestId('map-panel')).toHaveCount(0);
});

test('proposal cards show plain-word arguments, and a tap sends the button only', async ({ page, context, baseURL }) => {
	const { chat } = await openThread(page, context, baseURL!);
	const note = item(page, 4).getByTestId('proposal');
	await expect(note.getByTestId('proposal-tool')).toHaveText('Save a note');
	const args = note.getByTestId('proposal-args');
	for (const text of ['Title', 'Oakwood Elementary is very good', 'Opinion', 'Likes', 'About', 'Millcreek', 'Subject', 'school: Oakwood Elementary']) await expect(args).toContainText(text);
	// No raw argument name and no JSON shows.
	await expect(note).not.toContainText('subject_kind');
	await expect(note).not.toContainText('{');
	await note.getByTestId('card-accept').click();
	await expect(note.getByTestId('proposal-state')).toHaveText('Done');
	await expect(note.getByTestId('card-accept')).toHaveCount(0);

	const job = item(page, 5).getByTestId('proposal');
	await expect(job.getByTestId('proposal-tool')).toHaveText('Start a cloud job');
	await expect(job.getByTestId('proposal-args')).toContainText('House research');
	await expect(job.getByTestId('proposal-args')).toContainText('1234 E Example Ave');
	await expect(job.getByTestId('proposal-args')).toContainText('Anna asked about the roof.');
	await job.getByTestId('card-start').click();
	await expect(job.getByTestId('proposal-state')).toHaveText('Done');
	expect(chat.calls.filter((c) => c.path.includes('/card/') || c.path.includes('/cloud-job/'))).toEqual([
		{ method: 'POST', path: `/api/threads/${TID}/messages/4/card/accept`, body: null },
		{ method: 'POST', path: `/api/threads/${TID}/messages/5/cloud-job/start`, body: null }
	]);
});

test('"Seen by" updates', async ({ page, context, baseURL }) => {
	const { chat } = await openThread(page, context, baseURL!);
	await expect(page.getByTestId('seen-by')).toHaveCount(1);
	await expect(item(page, 1).getByTestId('seen-by')).toHaveText('Seen by Anna');
	await emit(page, 'chat.read', { thread_id: TID, user_id: 2, person: 'Anna', last_read_id: 5, updated_at: '2026-11-14T18:09:00Z' }, 30);
	await expect(item(page, 5).getByTestId('seen-by')).toHaveText('Seen by Anna');
	await expect(page.getByTestId('seen-by')).toHaveCount(1);
	// A mark of another thread and an older mark change nothing.
	await emit(page, 'chat.read', { thread_id: 77, user_id: 2, person: 'Anna', last_read_id: 2, updated_at: 'x' }, 31);
	await emit(page, 'chat.read', { thread_id: TID, user_id: 2, person: 'Anna', last_read_id: 3, updated_at: 'x' }, 32);
	await expect(item(page, 5).getByTestId('seen-by')).toHaveText('Seen by Anna');
	// The open thread sends the read mark of the viewer. The own mark shows no "Seen by".
	await expect.poll(() => chat.calls.filter((c) => c.path.endsWith('/read')).map((c) => c.body)).toEqual([{ last_read_id: 5 }]);
	await expect(page.getByTestId('seen-by')).toHaveCount(1);
});

test('the composer: @scout, Ask Scout and Think harder', async ({ page, context, baseURL }) => {
	const { chat } = await openThread(page, context, baseURL!);
	const text = page.getByTestId('composer-text');
	await text.pressSequentially('Is it near a train? @sc');
	await page.getByTestId('mention-suggest').click();
	await expect(text).toHaveValue('Is it near a train? @scout ');
	await page.getByTestId('think-harder').check();
	await page.getByTestId('send').click();
	await expect(page.getByTestId('message').last()).toContainText('Is it near a train? @scout');
	await expect(text).toHaveValue('');
	await expect(page.getByTestId('think-harder')).not.toBeChecked();
	// Scout was asked. The page waits for the reply.
	await expect(page.getByTestId('thinking')).toBeVisible();

	await text.fill('And the price?');
	await page.getByTestId('ask-scout').click();
	await expect(page.getByTestId('message').last()).toContainText('And the price?');
	const posts = chat.calls.filter((c) => c.method === 'POST' && c.path.endsWith('/messages')).map((c) => c.body as Record<string, unknown>);
	expect(posts.map((b) => [b.body, b.ask_scout, b.think_harder])).toEqual([
		['Is it near a train? @scout', false, true],
		['And the price?', true, false]
	]);
	expect(posts[0].client_msg_id).toMatch(/^[0-9a-f-]{36}$/);
	expect(posts[0].client_msg_id).not.toBe(posts[1].client_msg_id);

	// The answer rule "Never" turns Ask Scout off.
	await page.getByTestId('ai-mode').selectOption('off');
	await text.fill('x');
	await expect(page.getByTestId('ask-scout')).toBeDisabled();
	await expect(page.getByTestId('send')).toBeEnabled();
});

test('Pin opens the pin sheet and saves one pin', async ({ page, context, baseURL }) => {
	const { chat } = await openThread(page, context, baseURL!);
	// A proposal card has no Pin.
	await expect(item(page, 4).getByTestId('pin')).toHaveCount(0);
	await item(page, 2).getByTestId('pin').click();
	const sheet = page.getByTestId('pin-sheet');
	await expect(sheet.getByTestId('pin-title')).toHaveValue('The home [[listing:11]] is in [[area:7]]. Not in the refs: [[listing:999]].');
	await sheet.getByTestId('pin-title').fill('Millcreek home');
	await sheet.getByRole('button', { name: 'Schools' }).click();
	await sheet.getByLabel('area: Millcreek').uncheck();
	await sheet.getByTestId('pin-save').click();
	await expect(sheet).toHaveCount(0);
	expect(chat.calls.filter((c) => c.path === '/api/plan/pins').map((c) => c.body)).toEqual([
		{ message_id: 2, title: 'Millcreek home', body: '', topics: ['schools'], links: [{ type: 'listing', id: 11 }] }
	]);
});

test('after the stream connects again, the page loads the missed messages', async ({ page, context, baseURL }) => {
	const { chat } = await openThread(page, context, baseURL!);
	chat.messages.push(msg(6, { author_user_id: 2, body: 'Sent while the phone slept.' }));
	await emit(page, 'ready', { heartbeat_s: 30, replayed: 0, thread_id: TID }, 40);
	await expect(item(page, 6)).toContainText('Sent while the phone slept.');
});

test('the thread works at 375 px width with no horizontal scroll', async ({ page, context, baseURL }) => {
	await page.setViewportSize({ width: 375, height: 700 });
	const { chat } = await openThread(page, context, baseURL!);
	const reply = msg(6, { author_kind: 'ai', state: 'streaming', body: '' });
	chat.messages.push(reply);
	chat.streaming = [{ message_id: 6, body: '', next_seq: 0 }];
	await emit(page, 'chat.message', { thread_id: TID, message: reply }, 10);
	await emit(page, 'chat.delta', { thread_id: TID, message_id: 6, seq: 0, text: `https://evil.example/${LONG_WORD} | a | very | wide | table |` });
	await expect(page.getByTestId('stop')).toBeVisible();
	const widths = () =>
		page.evaluate(() => {
			const c = document.querySelector('.content')!;
			return [document.documentElement.scrollWidth, window.innerWidth, c.scrollWidth, c.clientWidth];
		});
	let [sw, iw, cw, cc] = await widths();
	expect(iw).toBe(375);
	expect(sw).toBeLessThanOrEqual(iw);
	expect(cw).toBeLessThanOrEqual(cc);
	// The composer buttons stay in the view, and each one has a touch target of 44 pixels.
	for (const id of ['send', 'ask-scout', 'stop']) {
		const box = (await page.getByTestId(id).boundingBox())!;
		expect(box.x).toBeGreaterThanOrEqual(0);
		expect(box.x + box.width).toBeLessThanOrEqual(375);
		expect(box.height).toBeGreaterThanOrEqual(44);
	}
	await page.getByTestId('show-on-map').click();
	await expect(page.getByTestId('map-chips').getByTestId('chip')).toHaveCount(3);
	await item(page, 2).getByTestId('pin').click();
	await expect(page.getByTestId('pin-sheet')).toBeVisible();
	[sw, iw, cw, cc] = await widths();
	expect(sw).toBeLessThanOrEqual(iw);
	expect(cw).toBeLessThanOrEqual(cc);
	await page.getByRole('button', { name: 'Cancel' }).click();
	await page.goto('/plan/threads');
	await expect(page.getByTestId('thread-row')).toHaveCount(1);
	await noHorizontalScroll(page);
});
