// Tests of the resume, restart, offline page, navigation and reminder rules. No network.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { navigateInApp, type NavigateHost } from '../src/navigate.ts';
import {
	BOUNCE_WINDOW_MS,
	OfflineController,
	RETRY_DELAYS_MS,
	RETURN_URL,
	fetchProbe,
	retryDelay,
	startAttempt,
	type OfflineDeps
} from '../src/offline.ts';
import type { KeyValueStore } from '../src/push.ts';
import { buildAgeDays, buildDate, expiryDate, reminderLevel, reminderText, takeReminderSlot } from '../src/reminder.ts';
import { BackgroundClock, LAST_PATH_KEY, RESTORE_MAX_AGE_MS, isColdStart, pathToRestore, recordPath } from '../src/resume.ts';

function memoryStore(): KeyValueStore {
	const data = new Map<string, string>();
	return { getItem: (k) => data.get(k) ?? null, setItem: (k, v) => void data.set(k, v) };
}

const brokenStore: KeyValueStore = {
	getItem: () => {
		throw new Error('blocked');
	},
	setItem: () => {
		throw new Error('blocked');
	}
};

// Resume and restart.

test('recordPath and pathToRestore keep the last view for 12 hours', () => {
	const s = memoryStore();
	recordPath(s, '/map?c=40.7,-111.9,12&sel=listing:3', 1000);
	assert.equal(pathToRestore(s, '/', 2000), '/map?c=40.7,-111.9,12&sel=listing:3');
	assert.equal(pathToRestore(s, '/', 1000 + RESTORE_MAX_AGE_MS + 1), null, 'too old');
	assert.equal(pathToRestore(s, '/l/4', 2000), null, 'a reload of a view keeps that view');
	assert.equal(pathToRestore(s, '/', 500), null, 'a clock that went back');
});

test('recordPath ignores unsafe paths, pathToRestore ignores damaged values', () => {
	const s = memoryStore();
	recordPath(s, '/api/x', 1);
	assert.equal(s.getItem(LAST_PATH_KEY), null);
	s.setItem(LAST_PATH_KEY, '{bad json');
	assert.equal(pathToRestore(s, '/', 2), null);
	s.setItem(LAST_PATH_KEY, JSON.stringify({ path: '//evil.example', at: 1 }));
	assert.equal(pathToRestore(s, '/', 2), null);
	s.setItem(LAST_PATH_KEY, JSON.stringify({ path: '/', at: 1 }));
	assert.equal(pathToRestore(s, '/', 2), null, 'the root needs no restore');
	recordPath(brokenStore, '/l/1', 1);
	assert.equal(pathToRestore(brokenStore, '/', 2), null);
});

test('isColdStart is true one time for each session store', () => {
	const s = memoryStore();
	assert.equal(isColdStart(s), true);
	assert.equal(isColdStart(s), false);
	assert.equal(isColdStart(brokenStore), false);
});

test('BackgroundClock measures the time between pause and resume', () => {
	const c = new BackgroundClock();
	assert.equal(c.resume(100), 0);
	c.pause(1000);
	assert.equal(c.resume(61_000), 60_000);
	assert.equal(c.resume(70_000), 0);
	c.pause(5000);
	assert.equal(c.resume(4000), 0, 'never negative');
});

// Navigation.

function fakeHost(current = '/', opts: { hook?: (p: string) => unknown; clickFails?: boolean } = {}) {
	const log: string[] = [];
	const host: NavigateHost = {
		hook: () => opts.hook,
		clickLink: (p) => {
			if (opts.clickFails) throw new Error('no DOM');
			log.push(`click ${p}`);
		},
		assign: (p) => void log.push(`assign ${p}`),
		current: () => current
	};
	return { host, log };
}

test('navigateInApp uses the web app hook first', () => {
	const seen: string[] = [];
	const { host, log } = fakeHost('/', { hook: (p) => seen.push(p) });
	assert.equal(navigateInApp(host, '/l/9'), 'hook');
	assert.deepEqual(seen, ['/l/9']);
	assert.deepEqual(log, []);
});

test('navigateInApp falls back to a link click, then to a page load', () => {
	const a = fakeHost('/');
	assert.equal(navigateInApp(a.host, '/l/9'), 'link');
	assert.deepEqual(a.log, ['click /l/9']);
	const b = fakeHost('/', {
		hook: () => {
			throw new Error('router not ready');
		},
		clickFails: true
	});
	assert.equal(navigateInApp(b.host, '/l/9'), 'assign');
	assert.deepEqual(b.log, ['assign /l/9']);
});

test('navigateInApp refuses unsafe paths and skips the current view', () => {
	const { host, log } = fakeHost('/l/9');
	assert.equal(navigateInApp(host, 'https://evil.example/'), 'refused');
	assert.equal(navigateInApp(host, '/api/x'), 'refused');
	assert.equal(navigateInApp(host, '/l/9'), 'same');
	assert.deepEqual(log, []);
});

// Offline page.

function offlineDeps(results: boolean[], visible = true) {
	const timers = new Map<number, { fn: () => void; ms: number }>();
	let id = 0;
	const left: string[] = [];
	const statuses: string[] = [];
	let probes = 0;
	const d: OfflineDeps = {
		probe: async () => {
			probes++;
			return results.shift() ?? false;
		},
		leave: (u) => void left.push(u),
		schedule: (fn, ms) => {
			timers.set(++id, { fn, ms });
			return id;
		},
		cancel: (i) => void timers.delete(i),
		isVisible: () => visible,
		isOnline: () => true,
		status: (t) => void statuses.push(t)
	};
	return { d, timers, left, statuses, probes: () => probes, setVisible: (v: boolean) => (visible = v) };
}

async function fireNext(timers: Map<number, { fn: () => void; ms: number }>): Promise<number> {
	const [first] = timers.entries();
	assert.ok(first, 'a timer exists');
	timers.delete(first[0]);
	first[1].fn();
	await new Promise((r) => setImmediate(r));
	return first[1].ms;
}

test('retryDelay grows and then stays at 30 seconds', () => {
	assert.equal(retryDelay(0), RETRY_DELAYS_MS[0]);
	assert.equal(retryDelay(1), RETRY_DELAYS_MS[1]);
	assert.equal(retryDelay(99), 30000);
	assert.equal(retryDelay(-1), RETRY_DELAYS_MS[0]);
});

test('offline page: checks with back-off and opens the app when the server answers', async () => {
	const x = offlineDeps([false, false, true]);
	const c = new OfflineController(x.d);
	c.start();
	assert.equal(await fireNext(x.timers), 2000);
	assert.equal(await fireNext(x.timers), 4000);
	assert.equal(await fireNext(x.timers), 8000);
	assert.deepEqual(x.left, [RETURN_URL]);
	assert.equal(x.timers.size, 0, 'no timer after the return');
	assert.ok(RETURN_URL.endsWith('/#shell-restore'));
});

test('offline page: the online event checks at once and resets the back-off', async () => {
	const x = offlineDeps([false, true]);
	const c = new OfflineController(x.d);
	c.start();
	await fireNext(x.timers);
	c.onOnline();
	await new Promise((r) => setImmediate(r));
	assert.equal(x.probes(), 2);
	assert.deepEqual(x.left, [RETURN_URL]);
});

test('offline page: no timer in the background, a check on return to the foreground', async () => {
	const x = offlineDeps([true], false);
	const c = new OfflineController(x.d);
	c.start();
	assert.equal(x.timers.size, 0);
	x.setVisible(true);
	c.onVisible();
	await new Promise((r) => setImmediate(r));
	assert.deepEqual(x.left, [RETURN_URL]);
});

test('offline page: a second check during a check does nothing', async () => {
	let release: (v: boolean) => void = () => {};
	const x = offlineDeps([]);
	x.d.probe = () => new Promise<boolean>((r) => (release = r));
	const c = new OfflineController(x.d);
	const first = c.checkNow();
	assert.equal(await c.checkNow(), false);
	release(true);
	assert.equal(await first, true);
	assert.deepEqual(x.left, [RETURN_URL]);
});

test('fetchProbe: only an answer with a 2xx status is true', async () => {
	const ok = (async () => new Response(null, { status: 200 })) as typeof fetch;
	assert.equal(await fetchProbe(ok, 'https://app.scoutguide.net/healthz'), true);
	for (const status of [401, 403, 404, 500, 502, 503, 523, 530]) {
		const bad = (async () => new Response(null, { status })) as typeof fetch;
		assert.equal(await fetchProbe(bad, 'https://app.scoutguide.net/healthz'), false, String(status));
	}
	// A "no-cors" request gives an opaque answer (type "opaque", status 0). The probe must not accept it.
	const opaque = (async () => ({ ok: false, status: 0, type: 'opaque' })) as unknown as typeof fetch;
	assert.equal(await fetchProbe(opaque, 'https://app.scoutguide.net/healthz'), false);
	// The browser rejects a CORS request when the answer has no Access-Control-Allow-Origin header.
	const fail = (async () => Promise.reject(new TypeError('Load failed'))) as typeof fetch;
	assert.equal(await fetchProbe(fail, 'https://app.scoutguide.net/healthz'), false);
	const hang = ((_u: string, init: RequestInit) =>
		new Promise((_r, reject) => init.signal?.addEventListener('abort', () => reject(new Error('aborted'))))) as unknown as typeof fetch;
	assert.equal(await fetchProbe(hang, 'https://app.scoutguide.net/healthz', 20), false);
	let init: RequestInit = {};
	const spy = (async (_u: string, i: RequestInit) => {
		init = i;
		return new Response(null);
	}) as unknown as typeof fetch;
	await fetchProbe(spy);
	assert.equal(init.mode, 'cors');
	assert.equal(init.credentials, 'omit');
	assert.equal(init.cache, 'no-store');
	assert.equal(init.headers, undefined, 'no header that starts a preflight request');
});

test('offline page: a new load soon after a return keeps the back-off', async () => {
	// The page left to the app, and the shell showed the page again (for example an HTTP 5xx of the app).
	assert.equal(startAttempt({ attempt: 0, leftAt: 1000 }, 3000), 1);
	assert.equal(startAttempt({ attempt: 3, leftAt: 1000 }, 3000), 4);
	assert.equal(startAttempt({ attempt: 0, leftAt: 1000 }, 1000 + BOUNCE_WINDOW_MS), 0, 'an old return does not count');
	assert.equal(startAttempt({ attempt: 0, leftAt: 5000 }, 3000), 0, 'a time in the future does not count');
	assert.equal(startAttempt(null, 3000), 0);
	for (const bad of [{}, { attempt: 'x', leftAt: 1 }, { attempt: -1, leftAt: 2999 }, { attempt: 1.5, leftAt: 2999 }, 'x', 7]) {
		assert.equal(startAttempt(bad, 3000), 0, JSON.stringify(bad));
	}
	const left: unknown[] = [];
	const x = offlineDeps([false, true]);
	x.d.onLeave = (attempt) => void left.push(attempt);
	const c = new OfflineController(x.d, 2);
	c.start();
	assert.equal(await fireNext(x.timers), 8000, 'the first wait uses the start attempt');
	assert.equal(await fireNext(x.timers), 15000);
	assert.deepEqual(x.left, [RETURN_URL]);
	assert.deepEqual(left, [3], 'the page records the attempt count before it leaves');
});

// TestFlight reminder.

const day = (iso: string) => Date.parse(`${iso}T12:00:00Z`);

test('buildDate reads YYYYMMDDNN and refuses other forms', () => {
	assert.equal(buildDate('2026111401')?.toISOString().slice(0, 10), '2026-11-14');
	for (const bad of ['1', '20261114', '2026113201', '2026021301x', '2025123101', 'abc', undefined]) {
		assert.equal(buildDate(bad), null, String(bad));
	}
});

test('reminder levels: day 60 reminds, day 80 is urgent, day 90 is expired', () => {
	const b = '2026111401';
	assert.equal(reminderLevel(buildAgeDays(b, day('2027-01-12'))), 'none'); // day 59
	assert.equal(reminderLevel(buildAgeDays(b, day('2027-01-13'))), 'remind'); // day 60
	assert.equal(reminderLevel(buildAgeDays(b, day('2027-02-02'))), 'urgent'); // day 80
	assert.equal(reminderLevel(buildAgeDays(b, day('2027-02-12'))), 'expired'); // day 90
	assert.equal(reminderLevel(buildAgeDays('1', day('2027-02-12'))), 'none', 'no date in the build number');
	assert.equal(expiryDate(b), '2027-02-12');
	// The bar is short. The upload instruction is in the system alert of the worker and in the runbook.
	assert.equal(reminderText('remind', b), 'Build stops on 2027-02-12');
	assert.equal(reminderText('urgent', b), 'Build stops on 2027-02-12');
	assert.equal(reminderText('expired', b), 'Build stopped on 2027-02-12');
	for (const level of ['remind', 'urgent', 'expired'] as const) {
		assert.doesNotMatch(reminderText(level, b) ?? '', /TestFlight|runbook|Upload/i, level);
	}
	assert.equal(reminderText('none', b), null);
	assert.equal(reminderText('remind', 'no-date'), null);
});

test('the reminder shows one time each day', () => {
	const s = memoryStore();
	assert.equal(takeReminderSlot(s, day('2027-01-13')), true);
	assert.equal(takeReminderSlot(s, day('2027-01-13') + 3600_000), false);
	assert.equal(takeReminderSlot(s, day('2027-01-14')), true);
	assert.equal(takeReminderSlot(brokenStore, day('2027-01-14')), true);
});
