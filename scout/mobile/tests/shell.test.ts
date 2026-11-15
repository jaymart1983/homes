// Smoke tests of the shell script (src/shell.ts) with a fake window and fake native plugins. No network.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { startShell } from '../src/shell.ts';

type Fn = (arg: unknown) => void;

function fakeStorage(): Storage {
	const m = new Map<string, string>();
	return {
		get length() {
			return m.size;
		},
		clear: () => m.clear(),
		getItem: (k) => m.get(k) ?? null,
		key: (i) => [...m.keys()][i] ?? null,
		removeItem: (k) => void m.delete(k),
		setItem: (k, v) => void m.set(k, String(v))
	};
}

interface FakeOptions {
	origin?: string;
	path?: string;
	hash?: string;
	native?: boolean;
	launchUrl?: string;
	build?: string;
	local?: Storage;
}

function fakeWindow(o: FakeOptions = {}) {
	const pluginListeners = new Map<string, Fn>();
	const winListeners = new Map<string, Fn[]>();
	const navigated: string[] = [];
	const posts: { url: string; body: string }[] = [];
	const deletes: string[] = [];
	const pushCalls = { register: 0, unregister: 0 };
	const events: { type: string; detail: unknown }[] = [];
	const bodyChildren: unknown[] = [];
	const loc = { origin: o.origin ?? 'https://app.scoutguide.net', pathname: o.path ?? '/', search: '', hash: o.hash ?? '' };
	const addListener = (name: string) => async (event: string, fn: Fn) => {
		pluginListeners.set(`${name}:${event}`, fn);
		return { remove: async () => {} };
	};
	const plugins: Record<string, unknown> = {
		App: {
			getInfo: async () => ({ build: o.build ?? TODAY_BUILD, version: '1.0', id: 'net.scoutguide.app', name: 'Scout Guide' }),
			getLaunchUrl: async () => (o.launchUrl ? { url: o.launchUrl } : undefined),
			addListener: addListener('App')
		},
		PushNotifications: {
			checkPermissions: async () => ({ receive: 'granted' }),
			requestPermissions: async () => ({ receive: 'granted' }),
			register: async () => void pushCalls.register++,
			unregister: async () => void pushCalls.unregister++,
			addListener: addListener('Push')
		},
		ScoutShell: { addListener: addListener('ScoutShell') }
	};
	const win = {
		location: { ...loc, assign: (p: string) => void navigated.push(`assign ${p}`) },
		Capacitor: {
			isNativePlatform: () => o.native ?? true,
			getPlatform: () => 'ios',
			registerPlugin: (name: string) => plugins[name]
		},
		localStorage: o.local ?? fakeStorage(),
		sessionStorage: fakeStorage(),
		history: {
			state: null,
			replaceState: (_s: unknown, _t: string, url: string) => {
				win.location.hash = '';
				win.location.pathname = url;
			}
		},
		document: {
			readyState: 'complete',
			cookie: '__Host-scout_csrf=tok',
			body: { firstElementChild: null, appendChild: (n: unknown) => void bodyChildren.push(n) },
			createElement: () => ({ style: {}, setAttribute() {}, append() {}, addEventListener() {}, remove() {} })
		},
		__scoutNavigate: (p: string) => void navigated.push(p),
		addEventListener: (t: string, fn: Fn) => winListeners.set(t, [...(winListeners.get(t) ?? []), fn]),
		dispatchEvent: (e: CustomEvent) => {
			events.push({ type: e.type, detail: e.detail });
			return true;
		},
		fetch: async (url: string, init: RequestInit) => {
			if (init.method === 'DELETE') {
				deletes.push(url);
				return new Response(null, { status: 204 });
			}
			posts.push({ url, body: String(init.body) });
			return new Response(JSON.stringify({ subscription: { id: 7 } }), { status: 201 });
		},
		setTimeout: (fn: () => void, ms: number) => setTimeout(fn, ms),
		clearTimeout: (id: ReturnType<typeof setTimeout>) => clearTimeout(id),
		crypto: globalThis.crypto,
		scoutShell: undefined as unknown
	};
	return { win, pluginListeners, navigated, posts, deletes, pushCalls, events, bodyChildren };
}

const TODAY_BUILD = new Date().toISOString().slice(0, 10).replaceAll('-', '') + '01';
const flush = () => new Promise((r) => setImmediate(r));
/** Wait until the check is true. The token upload waits for the SHA-256 of Web Crypto. */
async function until(check: () => boolean): Promise<void> {
	for (let i = 0; i < 200 && !check(); i++) await new Promise((r) => setTimeout(r, 5));
}

test('the shell does nothing outside the app origin or outside the native app', async () => {
	const other = fakeWindow({ origin: 'capacitor://localhost' });
	await startShell(other.win as never);
	assert.equal(other.win.scoutShell, undefined);
	const browser = fakeWindow({ native: false });
	await startShell(browser.win as never);
	assert.equal(browser.win.scoutShell, undefined);
});

test('the shell sets window.scoutShell and opens a universal link', async () => {
	const x = fakeWindow();
	await startShell(x.win as never);
	const api = x.win.scoutShell as { platform: string; build: string; pushState(): Promise<string> };
	assert.equal(api.platform, 'ios');
	assert.equal(api.build, TODAY_BUILD);
	assert.equal(await api.pushState(), 'granted');
	x.pluginListeners.get('App:appUrlOpen')?.({ url: 'https://app.scoutguide.net/l/77' });
	x.pluginListeners.get('App:appUrlOpen')?.({ url: 'https://evil.example/l/1' });
	await flush();
	assert.deepEqual(x.navigated, ['/l/77']);
});

test('a cold start with a launch link opens the link, not the last view', async () => {
	const local = fakeStorage();
	local.setItem('scout.shell.lastPath', JSON.stringify({ path: '/l/1', at: Date.now() }));
	const x = fakeWindow({ launchUrl: 'https://app.scoutguide.net/p/5', local });
	await startShell(x.win as never);
	await flush();
	assert.deepEqual(x.navigated, ['/p/5']);
});

test('a cold start without a link restores the last view', async () => {
	const local = fakeStorage();
	local.setItem('scout.shell.lastPath', JSON.stringify({ path: '/map?c=40,-111,12', at: Date.now() }));
	const x = fakeWindow({ local });
	await startShell(x.win as never);
	await flush();
	assert.deepEqual(x.navigated, ['/map?c=40,-111,12']);
});

test('the return from the offline page restores the last view and removes the marker', async () => {
	const local = fakeStorage();
	local.setItem('scout.shell.lastPath', JSON.stringify({ path: '/n/3', at: Date.now() }));
	const x = fakeWindow({ local, hash: '#shell-restore' });
	x.win.sessionStorage.setItem('scout.shell.started', '1');
	await startShell(x.win as never);
	await flush();
	assert.equal(x.win.location.hash, '');
	assert.deepEqual(x.navigated, ['/n/3']);
});

test('pause stores the view, resume sends scout:resume, a mail frame link opens in the app', async () => {
	const x = fakeWindow({ path: '/l/9' });
	await startShell(x.win as never);
	x.pluginListeners.get('App:pause')?.(undefined);
	assert.match(x.win.localStorage.getItem('scout.shell.lastPath') ?? '', /"\/l\/9"/);
	x.pluginListeners.get('App:resume')?.(undefined);
	assert.equal(x.events[0]?.type, 'scout:resume');
	x.pluginListeners.get('ScoutShell:appLink')?.({ path: '/e/2' });
	x.pluginListeners.get('ScoutShell:appLink')?.({ path: '//evil.example' });
	await flush();
	assert.deepEqual(x.navigated, ['/e/2']);
});

test('a push registration sends the token to the API', async () => {
	const x = fakeWindow();
	await startShell(x.win as never);
	x.pluginListeners.get('Push:registration')?.({ value: 'ab'.repeat(32) });
	await until(() => x.posts.length > 0);
	assert.equal(x.posts.length, 1);
	assert.equal(x.posts[0]?.url, '/api/push/subscriptions');
	assert.match(x.posts[0]?.body ?? '', /"platform":"ios"/);
});

test('disablePush removes the target before a logout, and the next resume registers again', async () => {
	const x = fakeWindow();
	await startShell(x.win as never);
	const api = x.win.scoutShell as { disablePush(): Promise<string> };
	assert.equal(x.pushCalls.register, 1, 'the start registers with the permission');
	x.pluginListeners.get('Push:registration')?.({ value: 'ab'.repeat(32) });
	await until(() => x.posts.length > 0);
	assert.equal(await api.disablePush(), 'removed');
	assert.deepEqual(x.deletes, ['/api/push/subscriptions/7']);
	assert.equal(x.pushCalls.unregister, 1);
	// The other person logs in. The resume sends no old token, and it registers again.
	x.win.document.cookie = '__Host-scout_csrf=other';
	x.pluginListeners.get('App:resume')?.(undefined);
	await until(() => x.pushCalls.register > 1);
	assert.equal(x.pushCalls.register, 2);
	assert.equal(x.posts.length, 1, 'the token of before the logout does not go to the server again');
	// The phone gives the token again. It goes to the server for the new session.
	x.pluginListeners.get('Push:registration')?.({ value: 'ab'.repeat(32) });
	await until(() => x.posts.length > 1);
	assert.equal(x.posts.length, 2);
});

test('a build of day 60 shows the reminder bar', async () => {
	const build = new Date(Date.now() - 61 * 86400_000).toISOString().slice(0, 10).replaceAll('-', '') + '01';
	const x = fakeWindow({ build });
	await startShell(x.win as never);
	await flush();
	assert.equal(x.bodyChildren.length, 1);
	const fresh = fakeWindow();
	await startShell(fresh.win as never);
	await flush();
	assert.equal(fresh.bodyChildren.length, 0);
});

test('the shell sets the badge at the start, at a resume and for the web app (M8b)', async () => {
	const x = fakeWindow();
	const counts: number[] = [];
	const gets: string[] = [];
	const register = x.win.Capacitor.registerPlugin;
	x.win.Capacitor.registerPlugin = (name: string) =>
		name === 'ScoutShell'
			? { ...(register(name) as object), setBadge: async (o: { count: number }) => void counts.push(o.count) }
			: register(name);
	let unread = 2;
	x.win.fetch = async (url: string, init: RequestInit) => {
		if (init.method !== 'GET') return new Response(null, { status: 201 });
		gets.push(url);
		return new Response(JSON.stringify({ own: { mailboxes: [{ role: 'inbox', unread_threads: unread }] }, alerts: null }), { status: 200 });
	};
	await startShell(x.win as never);
	await flush();
	assert.deepEqual(gets, ['/api/mail/mailboxes']);
	assert.deepEqual(counts, [2]);
	// The person read the mail on an other device. The resume reads the count again.
	unread = 0;
	x.pluginListeners.get('App:resume')?.(undefined);
	await flush();
	assert.deepEqual(counts, [2, 0]);
	const api = x.win.scoutShell as { setBadge(n: unknown): Promise<boolean> };
	assert.equal(await api.setBadge(7), true);
	assert.equal(await api.setBadge(-1), false);
	assert.deepEqual(counts, [2, 0, 7]);
});

test('without the native badge method the shell sends no mailbox request', async () => {
	const x = fakeWindow();
	await startShell(x.win as never);
	await flush();
	assert.deepEqual(x.posts, []);
	const api = x.win.scoutShell as { setBadge(n: number): Promise<boolean> };
	assert.equal(await api.setBadge(3), false);
});
