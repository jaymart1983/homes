// Unit tests of the draw order of the map pick and of the hover card data (owner, 2026-11-18).
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { inBox, topHit } from '../../src/lib/map/pick.ts';
import { peekOf, PEEKS, type PeekContext } from '../../src/lib/map/peeks.ts';

const ORDER = ['amenity-clusters-fill', 'places-points', 'events-points', 'listings-dots', 'listings-stacks', 'listings-price', 'listings-selected'];
const hit = (layer: string, id: number, rank?: number) => ({ layer: { id: layer }, properties: { id, rank } });

describe('map pick order', () => {
	it('takes the pill with the higher rank, as MapLibre draws it on top', () => {
		const hits = [hit('listings-price', 1, 10), hit('listings-price', 2, 30), hit('listings-price', 3, 20)];
		assert.equal(topHit(hits, ORDER)?.properties.id, 2);
	});
	it('a higher layer of the style wins', () => {
		assert.equal(topHit([hit('listings-price', 1, 99), hit('listings-selected', 2, 1)], ORDER)?.properties.id, 2);
		assert.equal(topHit([hit('listings-dots', 1), hit('listings-stacks', 2), hit('listings-price', 3, 0)], ORDER)?.properties.id, 3);
		assert.equal(topHit([hit('amenity-clusters-fill', 1), hit('events-points', 2), hit('places-points', 3)], ORDER)?.properties.id, 2);
	});
	it('keeps the MapLibre order for the same rank, and skips a layer that is not in the style', () => {
		assert.equal(topHit([hit('listings-price', 1, 5), hit('listings-price', 2, 5)], ORDER)?.properties.id, 1);
		assert.equal(topHit([hit('other', 1)], ORDER), null);
	});
	it('box test', () => {
		const b = { x0: 10, y0: 20, x1: 30, y1: 40 };
		assert.equal(inBox(b, 10, 40), true);
		assert.equal(inBox(b, 31, 30), false);
	});
});

describe('hover card data', () => {
	const ctx: PeekContext = { category: (k) => (k === 'grocery' ? 'Grocery' : 'Place'), rule: 'Walkable' };
	const f = (layer: string, properties: Record<string, unknown>, id?: number) => ({ layer: { id: layer }, properties, id });

	it('a place: name, category and status, address, the unverified note', () => {
		const p = peekOf(f('places-points', { name: 'Smiths', category: 'grocery', status: 'open', address_line: '1 Main St', city: 'Sandy', unverified: true }, 4), ctx);
		assert.deepEqual(p && { title: p.title, lines: p.lines, placeId: p.placeId }, { title: 'Smiths', lines: ['Grocery · Open', '1 Main St, Sandy', 'Location unverified'], placeId: 4 });
	});
	it('an event: title, date with the date count, venue', () => {
		const p = peekOf(f('events-points', { title: 'Jazz', starts_at: '2026-11-20T02:00:00Z', tz: 'America/Denver', count: 3, venue: 'Hall' }, 9), ctx)!;
		assert.equal(p.title, 'Jazz');
		assert.match(p.lines[0], /^Thu, Nov 19, 7:00\sPM · 3 dates$/);
		assert.equal(p.lines[1], 'Hall');
	});
	it('a cluster, a saved area, a stack and a parcel', () => {
		assert.deepEqual(peekOf(f('amenity-clusters-fill', { id: 'c1', area: 'Sandy', n_places: 12, homes: 340.4 }), ctx)?.lines, ['12 places', '340 homes']);
		assert.equal(peekOf(f('amenity-clusters-fill', { id: 'c1', area: 'Sandy' }), ctx)?.title, 'Walkable · Sandy');
		assert.deepEqual(peekOf(f('saved-area-line', { id: 2, name: 'East', listing_count: 1 }), ctx)?.lines, ['1 listing']);
		assert.equal(peekOf(f('listings-stacks', { id: 3, stack_n: 4, stack_key: 'k', address_line: '5 Elm' }, 3), ctx)?.title, '4 listings');
		assert.equal(peekOf(f('area-report-parcel-fill', { item_type: 'parcel', item_id: 8, title: '27-01' }), ctx)?.title, 'Parcel 27-01');
	});
	it('a layer with no peek gives no card', () => {
		assert.equal(peekOf(f('roads', {}), ctx), null);
		assert.ok(Object.keys(PEEKS).includes('events-points'));
	});
});
