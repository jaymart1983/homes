// Unit tests of the AiR map scope (stream S5): the visible ids, their cap, the mode default and the selection.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { buildScope, idsInBounds, scopeSelection, VISIBLE_CAP } from '../../src/lib/scope/build.ts';
import type { FeatureCollection } from '../../src/lib/map/layers/listings.ts';

function grid(n: number): FeatureCollection {
	return {
		type: 'FeatureCollection',
		features: Array.from({ length: n }, (_, i) => ({
			type: 'Feature' as const,
			id: i + 1,
			geometry: { type: 'Point', coordinates: [-111 + (i % 100) * 0.001, 40 + Math.floor(i / 100) * 0.001] },
			properties: { id: i + 1 }
		}))
	};
}

const BASE = {
	bounds: [-112, 39, -110, 41] as [number, number, number, number],
	zoom: 11.123,
	savedArea: null,
	shown: grid(10),
	listingsOn: true,
	layers: ['listings'],
	filters: { min_price: 500000 },
	selection: null
};

describe('visible ids', () => {
	it('are the listings inside the bounds', () => {
		const fc = grid(10);
		assert.deepEqual(idsInBounds(fc, [-110.9995, 39, -110.9965, 41]).ids, [2, 3, 4]);
		assert.deepEqual(idsInBounds(fc, null), { ids: [], total: 0 });
	});

	it('stop at the cap of 500, and the total counts each one', () => {
		const r = idsInBounds(grid(1200), [-112, 39, -110, 41]);
		assert.equal(VISIBLE_CAP, 500);
		assert.equal(r.ids.length, 500);
		assert.equal(r.total, 1200);
	});

	it('are empty when the listing layer is off', () => {
		const s = buildScope({ ...BASE, listingsOn: false });
		assert.deepEqual(s.visible_listing_ids, []);
		assert.equal(s.visible_listing_total, 0);
	});
});

describe('scope', () => {
	it('uses mode view when no saved area is selected', () => {
		const s = buildScope(BASE);
		assert.equal(s.mode, 'view');
		assert.equal(s.saved_area_id, null);
		assert.equal(s.zoom, 11.12);
		assert.equal(s.visible_listing_total, 10);
		assert.deepEqual(s.layers, ['listings']);
		assert.deepEqual(s.filters, { min_price: 500000 });
	});

	it('uses mode saved_area when an area is selected', () => {
		const s = buildScope({ ...BASE, savedArea: { id: 3, name: 'Lehi' } });
		assert.equal(s.mode, 'saved_area');
		assert.equal(s.saved_area_id, 3);
		assert.equal(s.saved_area_name, 'Lehi');
	});

	it('maps the selection', () => {
		assert.deepEqual(scopeSelection({ kind: 'listing', id: 4 }), { type: 'listing', id: 4 });
		assert.deepEqual(scopeSelection({ kind: 'place', id: 9, properties: {}, point: null }), { type: 'place', id: 9 });
		assert.deepEqual(scopeSelection({ kind: 'campground', properties: { id: 10 } }), { type: 'place', id: 10 });
		assert.deepEqual(scopeSelection({ kind: 'events', pins: [{ id: 22 }] }), { type: 'event', id: 22 });
		assert.deepEqual(scopeSelection({ kind: 'cluster', id: 'a:1' }), { type: 'cluster', id: 'a:1' });
		assert.equal(scopeSelection({ kind: 'stack', key: 'k', ids: [1, 2] }), null);
		assert.equal(scopeSelection(null), null);
	});
});
