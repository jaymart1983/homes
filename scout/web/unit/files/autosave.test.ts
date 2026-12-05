// Unit tests of the File autosave (AIR-PLAN S4). Fake timers. The tests send no request.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { Autosaver, type SaveState, type Timers } from '../../src/lib/files/autosave.ts';

class FakeTimers implements Timers {
	now = 0;
	private next = 1;
	private jobs = new Map<number, { at: number; fn: () => void }>();
	set(fn: () => void, ms: number): unknown {
		const id = this.next++;
		this.jobs.set(id, { at: this.now + ms, fn });
		return id;
	}
	clear(handle: unknown): void {
		this.jobs.delete(handle as number);
	}
	get pending(): number {
		return this.jobs.size;
	}
	/** Move the clock and run each due timer. */
	async advance(ms: number): Promise<void> {
		this.now += ms;
		for (const [id, job] of [...this.jobs]) {
			if (job.at <= this.now) {
				this.jobs.delete(id);
				job.fn();
			}
		}
		await settle();
	}
}

async function settle(): Promise<void> {
	for (let i = 0; i < 10; i++) await Promise.resolve();
}

function setup(save?: (v: string) => Promise<void>) {
	const timers = new FakeTimers();
	const saved: string[] = [];
	const states: SaveState[] = [];
	const saver = new Autosaver<string>({
		timers,
		delay: 800,
		save: save ?? (async (v) => void saved.push(v)),
		onState: (s) => states.push(s)
	});
	return { timers, saved, states, saver };
}

describe('File autosave', () => {
	it('saves once after 800 ms with no further change', async () => {
		const { timers, saved, saver } = setup();
		saver.change('a');
		await timers.advance(500);
		saver.change('ab');
		await timers.advance(500);
		assert.deepEqual(saved, []);
		assert.equal(saver.state, 'pending');
		await timers.advance(300);
		assert.deepEqual(saved, ['ab']);
		assert.equal(saver.state, 'saved');
	});

	it('runs one save at a time and saves a change made during a save', async () => {
		const { timers } = setup();
		const calls: string[] = [];
		let release: () => void = () => {};
		const gate = new Promise<void>((r) => (release = r));
		const slow = new Autosaver<string>({
			timers,
			delay: 800,
			save: async (v) => {
				calls.push(v);
				if (calls.length === 1) await gate;
			}
		});
		slow.change('one');
		await timers.advance(800);
		assert.equal(slow.state, 'saving');
		slow.change('two');
		await timers.advance(800);
		assert.deepEqual(calls, ['one'], 'The second save waits for the first.');
		release();
		await settle();
		await timers.advance(800);
		assert.deepEqual(calls, ['one', 'two']);
		assert.equal(slow.state, 'saved');
	});

	it('flush saves a waiting value at once', async () => {
		const { timers, saved, saver } = setup();
		saver.change('x');
		await saver.flush();
		assert.deepEqual(saved, ['x']);
		assert.equal(timers.pending, 0);
		assert.equal(saver.busy, false);
	});

	it('shows the error state and saves again on the next change', async () => {
		let fail = true;
		const saved: string[] = [];
		const { timers, saver, states } = setup(async (v) => {
			if (fail) throw new Error('offline');
			saved.push(v);
		});
		saver.change('a');
		await timers.advance(800);
		assert.equal(saver.state, 'error');
		fail = false;
		saver.change('ab');
		await timers.advance(800);
		assert.deepEqual(saved, ['ab']);
		assert.deepEqual(states, ['pending', 'saving', 'error', 'pending', 'saving', 'saved']);
	});

	it('cancel drops a waiting value', async () => {
		const { timers, saved, saver } = setup();
		saver.change('stale');
		saver.cancel();
		await timers.advance(2000);
		assert.deepEqual(saved, []);
		assert.equal(saver.state, 'saved');
	});
});
