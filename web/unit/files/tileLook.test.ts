// Unit tests of the File tile look (owner, 2026-11-18): color, pattern, initials and the stack step.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { PATTERNS, stackStep, tileInitials, tileLook } from '../../src/lib/files/tileLook.ts';

describe('File tile look', () => {
	it('gives the same look for the same id', () => {
		assert.deepEqual(tileLook(42), tileLook(42));
	});

	it('gives ten ids in a row ten patterns and hues far apart', () => {
		const looks = Array.from({ length: 10 }, (_, i) => tileLook(i + 1));
		assert.equal(new Set(looks.map((l) => l.pattern)).size, PATTERNS.length);
		for (let i = 1; i < looks.length; i++) {
			const d = Math.abs(looks[i].hue - looks[i - 1].hue);
			assert.ok(Math.min(d, 360 - d) > 60, `hue step ${d}`);
		}
	});

	it('makes initials from the title', () => {
		assert.equal(tileInitials('North End'), 'NE');
		assert.equal(tileInitials('boise'), 'BO');
		assert.equal(tileInitials('  '), '?');
	});

	it('packs the tiles tighter when there are more of them', () => {
		const few = stackStep(3, 700, 160);
		const many = stackStep(40, 700, 160);
		assert.ok(few > many);
		assert.ok(many * 39 + 160 <= 700);
		assert.equal(stackStep(1, 700, 160), 0.62 * 160);
		assert.equal(stackStep(500, 700, 160), 6);
	});
});
