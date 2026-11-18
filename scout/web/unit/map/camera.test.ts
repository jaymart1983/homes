// Unit tests of revealShift (round 4).
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { revealShift } from '../../src/lib/map/camera.ts';

describe('reveal a marker in the free part of the map', () => {
	const pad = { left: 8, right: 780 + 396, top: 112, bottom: 16 };
	it('keeps the map when the marker is in the free part', () => {
		assert.equal(revealShift([200, 300], [1600, 800], pad), null);
	});
	it('moves a hidden marker to the middle of the free part', () => {
		// The free part is x 8..424 and y 112..784. Its middle is (216, 448).
		assert.deepEqual(revealShift([900, 300], [1600, 800], pad), [900 - 216, 300 - 448]);
		assert.deepEqual(revealShift([200, 50], [1600, 800], pad), [200 - 216, 50 - 448]);
	});
});
