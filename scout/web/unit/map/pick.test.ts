// Unit tests of the draw order of the listing pick (owner, 2026-11-18).
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { inBox, topHit } from '../../src/lib/map/pick.ts';

const hit = (layer: string, id: number, rank?: number) => ({ layer: { id: layer }, properties: { id, rank } });

describe('listing pick order', () => {
	it('takes the pill with the higher rank, as MapLibre draws it on top', () => {
		const hits = [hit('listings-price', 1, 10), hit('listings-price', 2, 30), hit('listings-price', 3, 20)];
		assert.equal(topHit(hits)?.properties.id, 2);
	});
	it('the selected pill wins over each other pill, and a pill over a dot or a stack', () => {
		assert.equal(topHit([hit('listings-price', 1, 99), hit('listings-selected', 2, 1)])?.properties.id, 2);
		assert.equal(topHit([hit('listings-dots', 1), hit('listings-stacks', 2), hit('listings-price', 3, 0)])?.properties.id, 3);
		assert.equal(topHit([hit('listings-dots', 1), hit('listings-stacks', 2)])?.properties.id, 2);
	});
	it('keeps the MapLibre order for the same rank, and skips other layers', () => {
		assert.equal(topHit([hit('listings-price', 1, 5), hit('listings-price', 2, 5)])?.properties.id, 1);
		assert.equal(topHit([hit('events-points', 1)]), null);
	});
	it('box test', () => {
		const b = { x0: 10, y0: 20, x1: 30, y1: 40 };
		assert.equal(inBox(b, 10, 40), true);
		assert.equal(inBox(b, 31, 30), false);
	});
});
