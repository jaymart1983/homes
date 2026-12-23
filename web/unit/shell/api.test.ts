// Unit tests of the server restart rules of the API client (owner, 2026-11-18). No network: a fake transport.
import assert from 'node:assert/strict';
import { afterEach, describe, it } from 'node:test';
import { api, errorText, isIdempotent, isRestart, onReconnect, RESTART_TEXT, RestartError, retryDelays, transport, type ReconnectState } from '../../src/lib/api.ts';

const CF_PAGE = '<!DOCTYPE html><html><body>The host is configured as a Cloudflare Tunnel, but Cloudflare is currently unable to reach it.</body></html>';
const html = (status: number) => new Response(CF_PAGE, { status, headers: { 'content-type': 'text/html; charset=UTF-8' } });
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });

const realFetch = transport.fetch;
const realSleep = transport.sleep;
afterEach(() => {
	transport.fetch = realFetch;
	transport.sleep = realSleep;
});

/** Answer each call with the next item. An Error item is a network failure. */
function fake(items: (Response | Error)[]) {
	const calls: string[] = [];
	const waits: number[] = [];
	transport.fetch = async (input, init) => {
		calls.push(`${init.method} ${input}`);
		const next = items.shift();
		if (!next || next instanceof Error) throw next ?? new TypeError('Failed to fetch');
		return next;
	};
	transport.sleep = async (ms) => {
		waits.push(ms);
	};
	return { calls, waits };
}

function states(): { seen: ReconnectState[]; off: () => void } {
	const seen: ReconnectState[] = [];
	const off = onReconnect((s) => seen.push(s));
	return { seen, off };
}

describe('server restart classifier', () => {
	it('a proxy status, a non-JSON 5xx body and an HTML page are a restart', () => {
		for (const s of [502, 503, 504, 530, 522]) assert.equal(isRestart(s, 'text/html', false), true, String(s));
		assert.equal(isRestart(500, 'text/plain', false), true);
		assert.equal(isRestart(200, 'text/html', false), true);
	});
	it('an answer of the app is not a restart', () => {
		assert.equal(isRestart(500, 'application/json', true), false);
		assert.equal(isRestart(404, 'application/json', true), false);
		assert.equal(isRestart(200, 'application/json', true), false);
		assert.equal(isRestart(204, null, true), false);
	});
	it('the waits are 1, 2, 4, 8 s, then 8 s, about 60 s in all', () => {
		const d = retryDelays();
		assert.deepEqual(d.slice(0, 4), [1000, 2000, 4000, 8000]);
		assert.equal(d.reduce((a, b) => a + b, 0), 60_000);
		assert.ok(d.every((x) => x <= 8000));
	});
	it('only an idempotent method tries again', () => {
		assert.equal(isIdempotent('get'), true);
		assert.equal(isIdempotent('PUT'), true);
		assert.equal(isIdempotent('POST'), false);
		assert.equal(isIdempotent('PATCH'), false);
	});
});

describe('api() during a restart', () => {
	it('a GET tries again through 530 pages and a network failure, then gives the data and hides the toast', async () => {
		const f = fake([html(530), new TypeError('Failed to fetch'), html(502), json(200, { ok: 1 })]);
		const st = states();
		assert.deepEqual(await api('/api/x'), { ok: 1 });
		st.off();
		assert.equal(f.calls.length, 4);
		assert.deepEqual(f.waits, [1000, 2000, 4000]);
		assert.deepEqual(st.seen, ['ok', 'retrying', 'ok']);
	});
	it('a GET stops after the window with a short message and the failed state', async () => {
		const f = fake(Array.from({ length: 40 }, () => html(530)));
		const st = states();
		await assert.rejects(api('/api/x'), (err) => err instanceof RestartError && errorText(err) === RESTART_TEXT);
		st.off();
		assert.equal(f.waits.reduce((a, b) => a + b, 0), 60_000);
		assert.equal(st.seen.at(-1), 'failed');
		// The next answer of the app hides the toast.
		fake([json(200, {})]);
		await api('/api/y');
		const after = states();
		after.off();
		assert.deepEqual(after.seen, ['ok']);
	});
	it('a POST does not try again and shows no Cloudflare text', async () => {
		const f = fake([html(530), json(200, {})]);
		await assert.rejects(api('/api/send', { method: 'POST', body: { a: 1 } }), (err) => {
			assert.ok(err instanceof RestartError);
			assert.equal(errorText(err), RESTART_TEXT);
			assert.doesNotMatch(errorText(err), /Cloudflare|<html/i);
			return true;
		});
		assert.equal(f.calls.length, 1);
		assert.deepEqual(f.waits, []);
	});
	it('an app error keeps its own message', async () => {
		fake([json(404, { detail: 'The listing does not exist.' })]);
		await assert.rejects(api('/api/listings/9'), (err) => errorText(err) === 'The listing does not exist.');
	});
});
