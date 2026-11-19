// Unit tests of the app-wide tooltip (owner, 2026-11-18): which controls get one, and where it goes.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { placeTip, symbolOnly } from '../../src/lib/components/tooltip.ts';

describe('app tooltip', () => {
	it('is for controls that show only a symbol', () => {
		for (const t of ['', '⋮', '!', '✓', '×', '👍', '+', ' ‹ ']) assert.equal(symbolOnly(t), true, t);
		for (const t of ['Layers', 'Filter', 'Listings (2)', 'OK']) assert.equal(symbolOnly(t), false, t);
	});

	it('goes above the control, below it at the top edge, and stays in the window', () => {
		assert.deepEqual(placeTip({ left: 100, top: 200, width: 40, height: 40 }, 80, 24, 1000, 800), { left: 80, top: 168, below: false });
		assert.deepEqual(placeTip({ left: 100, top: 10, width: 40, height: 40 }, 80, 24, 1000, 800), { left: 80, top: 58, below: true });
		assert.equal(placeTip({ left: 990, top: 200, width: 10, height: 10 }, 120, 24, 1000, 800).left, 1000 - 120 - 4);
	});
});
