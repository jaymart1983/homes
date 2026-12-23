// Unit tests of the AiR thread state rules. The tests send no request.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import {
	addDelta,
	align,
	backoffMs,
	capReachedText,
	chipRefs,
	defaultMode,
	hasGap,
	lastId,
	pollAfter,
	newClientId,
	newStream,
	progressText,
	replyActions,
	runActive,
	isStale,
	lastExchange,
	shownBody,
	spendLine,
	spendTitle,
	activeRunsLine,
	runEndText,
	runKindText,
	timeline,
	textRefs,
	upsert
} from '../../src/lib/air/stream.ts';
import type { Msg, Run, Spend } from '../../src/lib/air/types.ts';

const SPEND: Spend = { cap_usd: 100, spent_usd: 12.3, reserved_usd: 0.5, period_start: '2026-11-01', resets_on: '2026-12-01', paused: false };

function run(p: Partial<Run>): Run {
	return { id: 1, kind: 'photo_review', task: 't', state: 'running', progress: { done: 3, total: 10 }, estimate_usd: 2, spent_usd: 0.4, file_id: null, error: null, ...p };
}

function msg(p: Partial<Msg>): Msg {
	return { id: 1, role: 'air', author_user_id: null, body: '', state: 'done', refs: [], created_at: '2026-11-17T00:00:00Z', ...p };
}

describe('deltas', () => {
	it('joins deltas in order from seq 0', () => {
		let b = newStream();
		b = addDelta(b, 0, 'Hel');
		b = addDelta(b, 1, 'lo');
		assert.equal(b.body, 'Hello');
		assert.equal(b.nextSeq, 2);
	});

	it('waits for a missing delta and ignores a repeat', () => {
		let b = addDelta(newStream(), 0, 'a');
		b = addDelta(b, 2, 'c');
		assert.equal(b.body, 'a');
		assert.ok(hasGap(b));
		b = addDelta(b, 1, 'b');
		assert.equal(b.body, 'abc');
		assert.ok(!hasGap(b));
		const same = addDelta(b, 1, 'b');
		assert.equal(same, b);
	});

	it('aligns to a known state and keeps later deltas', () => {
		let b = addDelta(newStream(), 3, 'd');
		b = align(b, 'abc', 3);
		assert.equal(b.body, 'abcd');
		assert.equal(align(b, 'ab', 2), b);
	});

	it('shows the streamed text only while the reply streams', () => {
		const b = addDelta(newStream(), 0, 'live text');
		assert.equal(shownBody(msg({ state: 'streaming', body: '' }), b), 'live text');
		assert.equal(shownBody(msg({ state: 'done', body: 'final' }), b), 'final');
		assert.equal(shownBody(msg({ state: 'streaming', body: 'x' }), undefined), 'x');
	});
});

describe('lists', () => {
	it('upserts by id in order', () => {
		let l = upsert([], { id: 3 });
		l = upsert(l, { id: 1 });
		l = upsert(l, { id: 3, x: 1 } as { id: number });
		assert.deepEqual(l.map((m) => m.id), [1, 3]);
		assert.equal(lastId(l), 3);
		assert.equal(lastId([]), 0);
	});

	it('waits longer after each error, at most 30 s', () => {
		assert.equal(backoffMs(0), 1000);
		assert.equal(backoffMs(2), 4000);
		assert.equal(backoffMs(20), 30_000);
	});
});

describe('scope and turns', () => {
	it('defaults to the selected Saved Area, else the view', () => {
		assert.equal(defaultMode(true), 'saved_area');
		assert.equal(defaultMode(false), 'view');
	});

	it('marks a streaming reply with no event for 60 s as stale', () => {
		const m = { id: 3, role: 'air', author_user_id: null, body: '', state: 'streaming', refs: [], created_at: '' } as Msg;
		assert.equal(isStale(m, 0, 59_000), false);
		assert.equal(isStale(m, 0, 61_000), true);
		assert.equal(isStale({ ...m, state: 'done' }, 0, 61_000), false);
	});

	it('finds the last question and its reply', () => {
		const u = (id: number) => ({ id, role: 'user', author_user_id: 1, body: 'q', state: 'done', refs: [], created_at: '' }) as Msg;
		const a = (id: number) => ({ ...u(id), role: 'air' }) as Msg;
		assert.equal(lastExchange([]), null);
		assert.deepEqual(lastExchange([a(1), u(2), a(3)]), { user: u(2), reply: a(3) });
		assert.deepEqual(lastExchange([u(2)]), { user: u(2), reply: null });
	});
});

describe('texts', () => {
	it('writes the spend line and the cap text', () => {
		assert.equal(spendLine(SPEND), '$12.30 this month');
		assert.equal(spendTitle(SPEND), 'AI cost this month. Limit $100.');
		assert.equal(capReachedText(SPEND), 'AiR reached the monthly limit of $100. It works again on 2026-12-01.');
	});

	it('shows run progress and the cancel state', () => {
		assert.equal(progressText(run({})), '3/10');
		assert.ok(runActive(run({ state: 'queued' })));
		assert.ok(!runActive(run({ state: 'done' })));
	});

	it('maps refs for the rich text and the chips', () => {
		const refs = [
			{ type: 'listing' as const, id: 4, label: '1 Main St' },
			{ type: 'file' as const, id: 9, label: 'Mountain views' },
			{ type: 'place' as const, id: 2, label: null }
		];
		assert.deepEqual(textRefs(refs), [
			{ entity_type: 'listing', entity_id: 4, name: '1 Main St' },
			{ entity_type: 'place', entity_id: 2, name: null }
		]);
		assert.deepEqual(chipRefs(refs).map((r) => r.type), ['file']);
	});

	it('makes distinct client ids', () => {
		assert.notEqual(newClientId(), newClientId());
	});
});

describe('pollAfter', () => {
	it('starts before the first streaming reply', () => {
		const list = [
			{ id: 3, state: 'done' },
			{ id: 4, state: 'streaming' },
			{ id: 6, state: 'streaming' },
			{ id: 7, state: 'done' }
		];
		assert.equal(pollAfter(list), 3);
	});

	it('gives the last id when no reply streams', () => {
		assert.equal(pollAfter([{ id: 2, state: 'done' }, { id: 9, state: 'failed' }]), 9);
		assert.equal(pollAfter([]), 0);
	});
});

describe('replyActions', () => {
	const ask: Msg = {
		id: 5,
		role: 'air',
		author_user_id: null,
		body: 'There are 423 listings here. Quick summary, or start a File with a full review?',
		state: 'done',
		refs: [],
		actions: [
			{ label: 'Quick summary', reply: 'Quick summary' },
			{ label: 'Start a File', reply: 'Start a File with a full review' }
		],
		created_at: ''
	};
	const user: Msg = { ...ask, id: 6, role: 'user', body: 'Quick summary', actions: [] };

	it('shows the buttons on the last done reply', () => {
		assert.deepEqual(replyActions([ask], ask).map((a) => a.label), ['Quick summary', 'Start a File']);
	});

	it('hides the buttons after the user answers', () => {
		assert.deepEqual(replyActions([ask, user], ask), []);
	});

	it('hides the buttons while the reply streams', () => {
		assert.deepEqual(replyActions([ask], { ...ask, state: 'streaming' }), []);
	});
});

describe('runs in the thread', () => {
	it('shows only active runs in the status line', () => {
		assert.equal(activeRunsLine([run({ state: 'done' }), run({ state: 'cap_reached' })]), '');
		assert.equal(activeRunsLine([run({ state: 'done' }), run({ id: 2 })]), 'Researching · Photo review 3/10');
		assert.equal(activeRunsLine([run({ kind: 'data_review', state: 'queued' }), run({ id: 2 })]), 'Researching · Full review queued +1');
		assert.equal(runKindText('area_research'), 'Area research');
		assert.equal(runEndText(run({ state: 'cap_reached' })), 'stopped: over the money left');
	});

	it('puts each finished run as one line at its end time, and no active run', () => {
		const m1 = msg({ id: 1, created_at: '2026-11-17T10:00:00Z' });
		const m2 = msg({ id: 2, created_at: '2026-11-17T12:00:00Z' });
		const old = run({ id: 7, state: 'cap_reached', finished_at: '2026-11-17T11:00:00Z' });
		const late = run({ id: 8, state: 'done', finished_at: '2026-11-17T13:00:00Z' });
		const live = run({ id: 9, state: 'running' });
		const items = timeline([m1, m2], [late, live, old]);
		assert.deepEqual(
			items.map((i) => (i.kind === 'msg' ? `m${i.msg.id}` : `r${i.run.id}`)),
			['m1', 'r7', 'm2', 'r8']
		);
	});
});
