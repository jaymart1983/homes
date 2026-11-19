// Tests of the native push registration (src/push.ts). The tests use a fake plugin and a fake POST. No network.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { test } from 'node:test';
import type { ActionPerformed, PermissionStatus, Token } from '@capacitor/push-notifications';
import {
	TOKEN_KEY,
	TOKEN_PATH,
	TOKEN_REFRESH_MS,
	NOTIFICATIONS_PATH,
	attachPushListeners,
	badgeCount,
	unreadCount,
	refreshBadge,
	setBadge,
	csrfFromCookies,
	disablePush,
	enablePush,
	linkOfNotification,
	pushState,
	refreshPush,
	sessionMark,
	uploadToken,
	type BadgeDeps,
	type KeyValueStore,
	type PushDeps,
	type PushPlugin
} from '../src/push.ts';

// A fake APNs token with low entropy. It is not a real device token.
const TOKEN = 'ab'.repeat(32);

function memoryStore(): KeyValueStore & { data: Map<string, string> } {
	const data = new Map<string, string>();
	return { data, getItem: (k) => data.get(k) ?? null, setItem: (k, v) => void data.set(k, v) };
}

type Fn = (arg: unknown) => void;

function fakePlugin(initial: PermissionStatus['receive'], afterRequest: PermissionStatus['receive'] = initial) {
	let receive = initial;
	const listeners = new Map<string, Fn>();
	const calls = { register: 0, request: 0, unregister: 0 };
	const plugin: PushPlugin = {
		checkPermissions: async () => ({ receive }),
		requestPermissions: async () => {
			calls.request++;
			receive = afterRequest;
			return { receive };
		},
		register: async () => {
			calls.register++;
		},
		unregister: async () => {
			calls.unregister++;
		},
		addListener: (async (event: string, fn: Fn) => {
			listeners.set(event, fn);
			return { remove: async () => void listeners.delete(event) };
		}) as PushPlugin['addListener']
	};
	return { plugin, calls, listeners };
}

const sha256 = async (text: string) => createHash('sha256').update(text).digest('hex');

function deps(over: Partial<PushDeps> = {}) {
	const posts: { path: string; body: unknown; headers: Record<string, string> }[] = [];
	const deletes: { path: string; headers: Record<string, string> }[] = [];
	const nav: string[] = [];
	const logs: string[] = [];
	let status = 201;
	let deleteStatus = 204;
	let rowId: unknown = 41;
	const d: PushDeps = {
		plugin: undefined,
		platform: 'ios',
		deviceLabel: 'iPhone app 1.0 (2026111401)',
		storage: memoryStore(),
		request: async (method, path, body, headers) => {
			if (method === 'DELETE') {
				deletes.push({ path, headers });
				return { status: deleteStatus, body: null };
			}
			posts.push({ path, body, headers });
			return { status, body: status < 300 ? { subscription: { id: rowId, platform: 'ios' } } : null };
		},
		digest: sha256,
		cookies: () => '__Host-scout_session=hidden; __Host-scout_csrf=csrf%2Bvalue',
		navigate: (p) => void nav.push(p),
		now: () => 1_000_000,
		log: (m) => void logs.push(m),
		...over
	};
	return {
		d,
		posts,
		deletes,
		nav,
		logs,
		setStatus: (s: number) => (status = s),
		setDeleteStatus: (s: number) => (deleteStatus = s),
		setRowId: (v: unknown) => (rowId = v)
	};
}

test('csrfFromCookies reads the CSRF cookie only', () => {
	assert.equal(csrfFromCookies('a=1; __Host-scout_csrf=x%3Dy; b=2'), 'x=y');
	assert.equal(csrfFromCookies('a=1'), '');
	assert.equal(csrfFromCookies('__Host-scout_csrf=%E0%A4%A'), '');
});

test('pushState without a plugin is unavailable and never prompts', async () => {
	const { d } = deps();
	assert.equal(await pushState(d), 'unavailable');
	assert.equal(await enablePush(d), 'unavailable');
});

test('enablePush asks once, then registers when granted', async () => {
	const f = fakePlugin('prompt', 'granted');
	const { d } = deps({ plugin: f.plugin });
	assert.equal(await enablePush(d), 'granted');
	assert.equal(f.calls.request, 1);
	assert.equal(f.calls.register, 1);
});

test('enablePush does not register when the person refuses', async () => {
	const f = fakePlugin('prompt', 'denied');
	const { d } = deps({ plugin: f.plugin });
	assert.equal(await enablePush(d), 'denied');
	assert.equal(f.calls.register, 0);
});

test('refreshPush registers only with an existing permission and never prompts', async () => {
	const ask = fakePlugin('prompt', 'granted');
	await refreshPush(deps({ plugin: ask.plugin }).d);
	assert.equal(ask.calls.request, 0);
	assert.equal(ask.calls.register, 0);
	const granted = fakePlugin('granted');
	await refreshPush(deps({ plugin: granted.plugin }).d);
	assert.equal(granted.calls.register, 1);
});

test('uploadToken sends the token with the CSRF header and stores it', async () => {
	const { d, posts } = deps();
	assert.equal(await uploadToken(d, TOKEN), 'sent');
	assert.equal(posts.length, 1);
	assert.equal(posts[0]?.path, TOKEN_PATH);
	assert.deepEqual(posts[0]?.body, { platform: 'ios', endpoint: TOKEN, device_label: 'iPhone app 1.0 (2026111401)' });
	assert.deepEqual(posts[0]?.headers, { 'X-CSRF-Token': 'csrf+value' });
	assert.ok(d.storage.getItem(TOKEN_KEY)?.includes(TOKEN));
});

test('uploadToken skips the same token until the refresh time', async () => {
	let now = 1_000_000;
	const { d, posts } = deps({ now: () => now });
	await uploadToken(d, TOKEN);
	assert.equal(await uploadToken(d, TOKEN), 'skipped');
	now += TOKEN_REFRESH_MS + 1;
	assert.equal(await uploadToken(d, TOKEN), 'sent');
	assert.equal(posts.length, 2);
});

test('enablePush sends a token that the shell stored 1 minute ago', async () => {
	// The server row can be disabled (APNs BadDeviceToken or 410, FCM UNREGISTERED) or removed in Settings.
	// A tap on "Turn on push" or "Renew push" must send the token again. The POST turns the row on again.
	let now = 1_000_000;
	const f = fakePlugin('granted');
	const x = deps({ plugin: f.plugin, now: () => now });
	await attachPushListeners(x.d);
	const register = async () => {
		f.listeners.get('registration')?.({ value: TOKEN } satisfies Token);
		await new Promise((r) => setImmediate(r));
	};
	await register();
	assert.equal(x.posts.length, 1, 'the first registration sends the token');
	now += 60_000;
	await refreshPush(x.d);
	await register();
	assert.equal(x.posts.length, 1, 'a start or a resume skips the same token');
	assert.equal(await enablePush(x.d), 'granted');
	await register();
	assert.equal(x.posts.length, 2, 'the tap sends the token again');
	assert.deepEqual(x.posts[1]?.body, { platform: 'ios', endpoint: TOKEN, device_label: 'iPhone app 1.0 (2026111401)' });
	await register();
	assert.equal(x.posts.length, 2, 'one tap gives one POST');
});

test('enablePush keeps the request to send until an upload succeeds', async () => {
	const f = fakePlugin('granted');
	let cookie = '__Host-scout_csrf=abc';
	const x = deps({ plugin: f.plugin, cookies: () => cookie });
	const l = await attachPushListeners(x.d);
	const register = async () => {
		f.listeners.get('registration')?.({ value: TOKEN } satisfies Token);
		await new Promise((r) => setImmediate(r));
	};
	await register();
	const id = (JSON.parse(x.d.storage.getItem(TOKEN_KEY) ?? '{}') as { id?: number }).id;
	assert.equal(id, 41);
	x.setStatus(503);
	await enablePush(x.d);
	await register();
	assert.equal(x.posts.length, 2);
	// The record keeps the row id for disablePush, and the request to send.
	assert.equal((JSON.parse(x.d.storage.getItem(TOKEN_KEY) ?? '{}') as { id?: number }).id, 41);
	x.setStatus(201);
	assert.equal(await l.retry(), 'sent', 'the next resume sends the token');
	assert.equal(await l.retry(), 'skipped');
	assert.equal(x.posts.length, 3);
	// The session ends before the tap: the upload waits for the login.
	await enablePush(x.d);
	cookie = 'none=1';
	await register();
	assert.equal(x.posts.length, 3);
	cookie = '__Host-scout_csrf=abc';
	assert.equal(await l.retry(), 'sent');
});

test('uploadToken with force ignores the refresh time', async () => {
	const { d, posts } = deps();
	assert.equal(await uploadToken(d, TOKEN), 'sent');
	assert.equal(await uploadToken(d, TOKEN), 'skipped');
	assert.equal(await uploadToken(d, TOKEN, { force: true }), 'sent');
	assert.equal(await uploadToken(d, TOKEN), 'skipped');
	assert.equal(posts.length, 2);
});

test('uploadToken sends a changed token at once', async () => {
	const { d, posts } = deps();
	await uploadToken(d, TOKEN);
	assert.equal(await uploadToken(d, 'cd'.repeat(32)), 'sent');
	assert.equal(posts.length, 2);
});

test('uploadToken without a session sends nothing and stores nothing', async () => {
	const { d, posts } = deps({ cookies: () => 'other=1' });
	assert.equal(await uploadToken(d, TOKEN), 'no-session');
	assert.equal(posts.length, 0);
	assert.equal(d.storage.getItem(TOKEN_KEY), null);
});

test('uploadToken keeps no record after a 401 or a server error', async () => {
	const x = deps();
	x.setStatus(401);
	assert.equal(await uploadToken(x.d, TOKEN), 'no-session');
	x.setStatus(500);
	assert.equal(await uploadToken(x.d, TOKEN), 'failed');
	assert.equal(x.d.storage.getItem(TOKEN_KEY), null);
	const thrown = deps({ request: async () => Promise.reject(new Error('offline')) });
	assert.equal(await uploadToken(thrown.d, TOKEN), 'failed');
});

test('uploadToken sends the token again at once when an other person logs in', async () => {
	// Review finding: the token stayed with the first person for up to 7 days.
	let cookie = '__Host-scout_csrf=first-login';
	const { d, posts } = deps({ cookies: () => cookie });
	assert.equal(await uploadToken(d, TOKEN), 'sent');
	assert.equal(await uploadToken(d, TOKEN), 'skipped');
	cookie = '__Host-scout_csrf=second-login';
	assert.equal(await uploadToken(d, TOKEN), 'sent', 'a new session sends the same token again');
	assert.equal(posts.length, 2);
	assert.deepEqual(posts[1]?.headers, { 'X-CSRF-Token': 'second-login' });
	assert.equal(await uploadToken(d, TOKEN), 'skipped');
	cookie = '__Host-scout_csrf=first-login';
	assert.equal(await uploadToken(d, TOKEN), 'sent', 'the first person again');
});

test('uploadToken sends the token again at once when the build changes', async () => {
	// The worker reads the build date from the device label (scout/scout/jobs/build_reminder.py).
	const x = deps();
	assert.equal(await uploadToken(x.d, TOKEN), 'sent');
	const next = deps({ storage: x.d.storage, deviceLabel: 'iPhone app 1.0 (2027010501)' });
	assert.equal(await uploadToken(next.d, TOKEN), 'sent');
	assert.equal((next.posts[0]?.body as { device_label: string }).device_label, 'iPhone app 1.0 (2027010501)');
	assert.equal(await uploadToken(next.d, TOKEN), 'skipped');
});

test('the stored record holds a session marker and the row id, not the CSRF value', async () => {
	const { d } = deps();
	await uploadToken(d, TOKEN);
	const raw = d.storage.getItem(TOKEN_KEY) ?? '';
	const record = JSON.parse(raw) as Record<string, unknown>;
	assert.equal(record.id, 41);
	assert.match(String(record.session), /^[0-9a-f]{64}$/);
	assert.equal(record.session, await sessionMark(d, 'csrf+value'));
	assert.doesNotMatch(raw, /csrf\+value|csrf%2Bvalue/);
	assert.notEqual(await sessionMark(d, 'csrf+value'), await sha256('csrf+value'), 'the marker is not the plain hash of the cookie');
});

test('uploadToken never skips without a session marker or with a record of an older shell', async () => {
	const broken = deps({ digest: async () => Promise.reject(new Error('no crypto')) });
	assert.equal(await sessionMark(broken.d, 'x'), '');
	assert.equal(await uploadToken(broken.d, TOKEN), 'sent');
	assert.equal(await uploadToken(broken.d, TOKEN), 'sent', 'no marker: send each time');
	const bad = deps({ digest: async () => 'not-a-hash' });
	assert.equal(await sessionMark(bad.d, 'x'), '');
	assert.equal(await sessionMark(deps().d, ''), '');
	const old = deps();
	old.d.storage.setItem(TOKEN_KEY, JSON.stringify({ token: TOKEN, at: 1_000_000 }));
	assert.equal(await uploadToken(old.d, TOKEN), 'sent', 'the old record has no marker');
	const noId = deps();
	for (const id of ['41', 0, -1, 1.5, null, undefined]) {
		noId.setRowId(id);
		noId.d.storage.setItem(TOKEN_KEY, '');
		await uploadToken(noId.d, TOKEN);
		assert.equal((JSON.parse(noId.d.storage.getItem(TOKEN_KEY) ?? '{}') as { id: unknown }).id, null, String(id));
	}
});

test('disablePush removes the server target, the local record and the registration', async () => {
	const f = fakePlugin('granted');
	const x = deps({ plugin: f.plugin });
	await uploadToken(x.d, TOKEN);
	assert.equal(await disablePush(x.d), 'removed');
	assert.deepEqual(x.deletes, [{ path: `${TOKEN_PATH}/41`, headers: { 'X-CSRF-Token': 'csrf+value' } }]);
	assert.equal(f.calls.unregister, 1);
	assert.equal(x.d.storage.getItem(TOKEN_KEY), '');
	// The next login sends the token again.
	assert.equal(await uploadToken(x.d, TOKEN), 'sent');
});

test('disablePush always stops the registration, also when the server call is not possible', async () => {
	// No upload before: the shell knows no row id.
	const none = fakePlugin('granted');
	const a = deps({ plugin: none.plugin });
	assert.equal(await disablePush(a.d), 'local-only');
	assert.equal(a.deletes.length, 0);
	assert.equal(none.calls.unregister, 1);

	// No session: no request.
	const f = fakePlugin('granted');
	let cookie = '__Host-scout_csrf=one';
	const b = deps({ plugin: f.plugin, cookies: () => cookie });
	await uploadToken(b.d, TOKEN);
	cookie = '';
	assert.equal(await disablePush(b.d), 'local-only');
	assert.equal(b.deletes.length, 0);
	assert.equal(f.calls.unregister, 1);
	assert.equal(b.d.storage.getItem(TOKEN_KEY), '');

	// The record is of an other session: the shell does not send the row id of the other person.
	const g = fakePlugin('granted');
	cookie = '__Host-scout_csrf=one';
	const c = deps({ plugin: g.plugin, cookies: () => cookie });
	await uploadToken(c.d, TOKEN);
	cookie = '__Host-scout_csrf=two';
	assert.equal(await disablePush(c.d), 'local-only');
	assert.equal(c.deletes.length, 0);
	assert.equal(g.calls.unregister, 1);

	// A server error or a network error: the phone still stops the registration.
	const h = fakePlugin('granted');
	const e = deps({ plugin: h.plugin });
	await uploadToken(e.d, TOKEN);
	e.setDeleteStatus(500);
	assert.equal(await disablePush(e.d), 'local-only');
	assert.equal(h.calls.unregister, 1);
	assert.ok(e.logs.some((m) => m.includes('status 500')));

	const i = fakePlugin('granted');
	const gone = deps({ plugin: i.plugin });
	await uploadToken(gone.d, TOKEN);
	gone.setDeleteStatus(404);
	assert.equal(await disablePush(gone.d), 'removed', 'a 404 means that no target remains');

	// Without the plugin (a browser) the call does nothing.
	const w = deps();
	assert.equal(await disablePush(w.d), 'unavailable');
	assert.equal(w.deletes.length, 0);

	// A failure of the native call does not reject.
	const bad = fakePlugin('granted');
	bad.plugin.unregister = async () => Promise.reject(new Error('native'));
	const z = deps({ plugin: bad.plugin });
	assert.equal(await disablePush(z.d), 'local-only');
});

test('uploadToken refuses a token with a bad form', async () => {
	const { d, posts } = deps();
	for (const bad of ['', 'short', `${TOKEN} x`, `${TOKEN}<`, 7, null]) {
		assert.equal(await uploadToken(d, bad), 'invalid');
	}
	assert.equal(posts.length, 0);
});

test('the device label has 120 characters or fewer', async () => {
	const { d, posts } = deps({ deviceLabel: 'x'.repeat(300) });
	await uploadToken(d, TOKEN);
	assert.equal((posts[0]?.body as { device_label: string }).device_label.length, 120);
});

test('linkOfNotification accepts only a safe app path', () => {
	const n = (data: unknown) => ({ id: '1', data }) as Parameters<typeof linkOfNotification>[0];
	assert.equal(linkOfNotification(n({ link: '/mail/thread/9' })), '/mail/thread/9');
	assert.equal(linkOfNotification(n({ link: 'https://evil.example/' })), null);
	assert.equal(linkOfNotification(n({ link: '//evil.example/' })), null);
	assert.equal(linkOfNotification(n({})), null);
	assert.equal(linkOfNotification(n('text')), null);
	assert.equal(linkOfNotification(undefined), null);
});

test('listeners: a registration uploads the token, a tap opens the link, retry sends after a login', async () => {
	const f = fakePlugin('granted');
	let cookie = 'none=1';
	const x = deps({ plugin: f.plugin, cookies: () => cookie });
	const l = await attachPushListeners(x.d);
	f.listeners.get('registration')?.({ value: TOKEN } satisfies Token);
	await new Promise((r) => setImmediate(r));
	assert.equal(x.posts.length, 0, 'no session: no upload');
	cookie = '__Host-scout_csrf=abc';
	assert.equal(await l.retry(), 'sent');
	const action: ActionPerformed = { actionId: 'tap', notification: { id: '1', data: { link: '/l/5' } } };
	f.listeners.get('pushNotificationActionPerformed')?.(action);
	f.listeners.get('pushNotificationActionPerformed')?.({ actionId: 'tap', notification: { id: '2', data: { link: 'https://evil.example' } } });
	assert.deepEqual(x.nav, ['/l/5']);
	// After disablePush the token is not valid. retry sends nothing.
	cookie = '__Host-scout_csrf=other';
	l.forget();
	assert.equal(await l.retry(), 'skipped');
	assert.equal(x.posts.length, 1);
	await l.detach();
	assert.equal(f.listeners.size, 0);
});

// Badge (M8b) -----------------------------------------------------------------------------------------

function badgeDeps(answer: { status: number; body: unknown } | Error, plugin = true) {
	const counts: number[] = [];
	const paths: string[] = [];
	const logs: string[] = [];
	let fail = false;
	const d: BadgeDeps = {
		badge: plugin
			? {
					setBadge: async ({ count }) => {
						if (fail) throw new Error('native error');
						counts.push(count);
					}
				}
			: undefined,
		get: async (path) => {
			paths.push(path);
			if (answer instanceof Error) throw answer;
			return answer;
		},
		log: (m) => void logs.push(m)
	};
	return { d, counts, paths, logs, failNative: () => (fail = true) };
}

// The answer of GET /api/notifications?unread=1 (scout/scout/api/notifications.py).
const inbox = (unread: unknown) => ({
	items: [{ id: 3, kind: 'file.comment', title: 'New comment', body: null, link: '/?file=12', created_at: '2026-11-18T10:00:00Z', read_at: null }],
	unread_count: unread
});

test('badgeCount accepts only a whole number from 0 and limits it to 9999', () => {
	assert.equal(badgeCount(0), 0);
	assert.equal(badgeCount(12), 12);
	assert.equal(badgeCount(123456), 9999);
	for (const bad of [-1, 1.5, NaN, Infinity, '3', null, undefined, true, {}]) assert.equal(badgeCount(bad), null);
});

test('unreadCount reads unread_count, the count of the Profile button', () => {
	assert.equal(unreadCount(inbox(3)), 3);
	assert.equal(unreadCount(inbox(0)), 0);
	assert.equal(unreadCount(inbox(123456)), 9999);
	assert.equal(unreadCount(inbox('3')), null);
	assert.equal(unreadCount(inbox(-1)), null);
	assert.equal(unreadCount({ unread_count: 2 }), 2);
	for (const bad of [null, undefined, 'text', 4, [], {}, { items: [] }, { own: { mailboxes: [] } }]) {
		assert.equal(unreadCount(bad), null);
	}
});

test('the badge reads the notifications API, not the removed mail API', () => {
	assert.equal(NOTIFICATIONS_PATH, '/api/notifications?unread=1');
	assert.doesNotMatch(NOTIFICATIONS_PATH, /mail/);
});

test('setBadge sends a valid count to the native plugin and refuses a bad value', async () => {
	const x = badgeDeps({ status: 200, body: null });
	assert.equal(await setBadge(x.d, 5), true);
	assert.equal(await setBadge(x.d, 0), true);
	assert.equal(await setBadge(x.d, -2), false);
	assert.equal(await setBadge(x.d, '7'), false);
	assert.deepEqual(x.counts, [5, 0]);
	x.failNative();
	assert.equal(await setBadge(x.d, 1), false);
	assert.equal(x.logs.length, 1);
	assert.equal(await setBadge(badgeDeps({ status: 200, body: null }, false).d, 1), false);
});

test('refreshBadge sets the badge to the unread notification count of the server', async () => {
	const x = badgeDeps({ status: 200, body: inbox(4) });
	assert.equal(await refreshBadge(x.d), 'set');
	assert.deepEqual(x.paths, [NOTIFICATIONS_PATH]);
	assert.deepEqual(x.counts, [4]);
	const zero = badgeDeps({ status: 200, body: inbox(0) });
	assert.equal(await refreshBadge(zero.d), 'set');
	assert.deepEqual(zero.counts, [0]);
});

test('refreshBadge keeps the badge without a session, after an error and without the plugin', async () => {
	for (const [answer, result] of [
		[{ status: 401, body: null }, 'no-session'],
		[{ status: 403, body: null }, 'no-session'],
		[{ status: 503, body: inbox(9) }, 'failed'],
		[{ status: 200, body: { items: [] } }, 'failed'],
		[new Error('offline'), 'failed']
	] as const) {
		const x = badgeDeps(answer);
		assert.equal(await refreshBadge(x.d), result);
		assert.deepEqual(x.counts, []);
	}
	const none = badgeDeps({ status: 200, body: inbox(4) }, false);
	assert.equal(await refreshBadge(none.d), 'unavailable');
	assert.deepEqual(none.paths, []);
});

test('a File or AiR notification opens its File', () => {
	assert.equal(linkOfNotification({ id: '1', data: { link: '/?file=12' } }), '/?file=12');
	// The APNs payload has "aps" beside "link". The shell reads only "link".
	assert.equal(linkOfNotification({ id: '1', data: { aps: { badge: 3 }, link: '/?file=12' } }), '/?file=12');
});
