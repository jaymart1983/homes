// Tests of the native push registration (src/push.ts). The tests use a fake plugin and a fake POST. No network.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { ActionPerformed, PermissionStatus, Token } from '@capacitor/push-notifications';
import {
	TOKEN_KEY,
	TOKEN_PATH,
	TOKEN_REFRESH_MS,
	attachPushListeners,
	csrfFromCookies,
	enablePush,
	linkOfNotification,
	pushState,
	refreshPush,
	uploadToken,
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
	const calls = { register: 0, request: 0 };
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
		addListener: (async (event: string, fn: Fn) => {
			listeners.set(event, fn);
			return { remove: async () => void listeners.delete(event) };
		}) as PushPlugin['addListener']
	};
	return { plugin, calls, listeners };
}

function deps(over: Partial<PushDeps> = {}) {
	const posts: { path: string; body: unknown; headers: Record<string, string> }[] = [];
	const nav: string[] = [];
	let status = 201;
	const d: PushDeps = {
		plugin: undefined,
		platform: 'ios',
		deviceLabel: 'iPhone app 1.0 (2026111401)',
		storage: memoryStore(),
		post: async (path, body, headers) => {
			posts.push({ path, body, headers });
			return status;
		},
		cookies: () => '__Host-scout_session=hidden; __Host-scout_csrf=csrf%2Bvalue',
		navigate: (p) => void nav.push(p),
		now: () => 1_000_000,
		log: () => {},
		...over
	};
	return { d, posts, nav, setStatus: (s: number) => (status = s) };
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
	const thrown = deps({ post: async () => Promise.reject(new Error('offline')) });
	assert.equal(await uploadToken(thrown.d, TOKEN), 'failed');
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
	await l.detach();
	assert.equal(f.listeners.size, 0);
});
