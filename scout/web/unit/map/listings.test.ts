// Unit tests of the listing markers (stream S5): no clusters, dot sizes by zoom, price pills and stacks.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import {
	DOT_RADIUS_STOPS,
	LISTING_CLICK_LAYERS,
	LISTING_LAYERS,
	listingLayerSpecs,
	listingSource,
	pillMetrics,
	pillRank,
	prepareListings,
	PRICE_ZOOM,
	priceLabel,
	stackIds,
	type FeatureCollection,
	type ListingColors
} from '../../src/lib/map/layers/listings.ts';

const COLORS: ListingColors = {
	listing: '#c2410c',
	legacy: '#8a6f5c',
	favorite: '#c99a06',
	cluster: '#1f6f5c',
	halo: '#ffffff',
	text: '#ffffff',
	labelText: '#1d1f22'
};

function point(id: number, lon: number, lat: number, price: number | null = 500000): FeatureCollection['features'][number] {
	return { type: 'Feature', id, geometry: { type: 'Point', coordinates: [lon, lat] }, properties: { list_price: price } };
}

const FC: FeatureCollection = {
	type: 'FeatureCollection',
	features: [point(1, -111.9, 40.7, 725000), point(2, -111.8, 40.6, 1150000), point(3, -111.7, 40.5, 640000), point(4, -111.7, 40.5, 410000), point(5, -111.6, 40.4, null)]
};

describe('listing source', () => {
	it('has no cluster flag', () => {
		const src = listingSource(FC);
		assert.equal(src.cluster, false);
		assert.equal(src.type, 'geojson');
		assert.ok(!('clusterMaxZoom' in src));
	});

	it('has no cluster layer', () => {
		const ids = listingLayerSpecs(true, COLORS).map((l) => l.id);
		assert.deepEqual(ids, LISTING_LAYERS);
		assert.ok(!ids.some((id) => String(id).includes('cluster')));
		assert.ok(!LISTING_CLICK_LAYERS.some((id) => id.includes('cluster')));
		assert.ok(!JSON.stringify(listingLayerSpecs(true, COLORS)).includes('point_count'));
	});
});

describe('dots', () => {
	it('show at each zoom and get smaller when the map zooms out', () => {
		const dots = listingLayerSpecs(true, COLORS).find((l) => l.id === 'listings-dots')!;
		assert.equal(dots.minzoom, undefined);
		assert.deepEqual(DOT_RADIUS_STOPS, [
			[6, 1.5],
			[9, 3],
			[12, 5],
			[15, 7]
		]);
		const radius = (dots.paint as Record<string, unknown>)['circle-radius'];
		assert.deepEqual(radius, ['interpolate', ['linear'], ['zoom'], 6, 1.5, 9, 3, 12, 5, 15, 7]);
		const color = JSON.stringify((dots.paint as Record<string, unknown>)['circle-color']);
		assert.ok(color.includes(COLORS.favorite), 'A favorite dot is gold.');
		assert.equal(dots.type, 'circle');
		assert.ok(!('text-field' in (dots.layout as object)), 'A dot has no label.');
	});
});

describe('price pills', () => {
	it('show from PRICE_ZOOM, do not overlap and sort favorites first', () => {
		const pill = listingLayerSpecs(true, COLORS).find((l) => l.id === 'listings-price')!;
		assert.equal(PRICE_ZOOM, 12.5);
		assert.equal(pill.minzoom, PRICE_ZOOM);
		const layout = pill.layout as Record<string, unknown>;
		assert.equal(layout['text-allow-overlap'], false);
		assert.equal(layout['icon-allow-overlap'], false);
		assert.equal(layout['icon-text-fit'], 'both');
		assert.deepEqual(layout['symbol-sort-key'], ['get', 'rank']);
		assert.ok(pillRank(true, 100000) < pillRank(false, 5000000), 'A favorite places before any other pill.');
		assert.ok(pillRank(false, 900000) < pillRank(false, 400000), 'A higher price places first.');
	});

	it('use short prices', () => {
		assert.equal(priceLabel(725000), '$725K');
		assert.equal(priceLabel(999_499), '$999K');
		assert.equal(priceLabel(999_500), '$1M');
		assert.equal(priceLabel(1_150_000), '$1.15M');
		assert.equal(priceLabel(12_500_000), '$12.5M');
		assert.equal(priceLabel(null), '');
		assert.equal(priceLabel(0), '');
	});

	it('keep the pointer out of the stretch zones', () => {
		const m = pillMetrics();
		const [a, b] = m.stretchX;
		const mid = m.width / 2;
		assert.ok(a[1] < mid && b[0] > mid);
		assert.ok(m.content[0] < m.content[2] && m.content[1] < m.content[3]);
		assert.ok(m.content[3] < m.height);
	});
});

describe('stacks', () => {
	it('rank the listings of one point and put a favorite first', () => {
		const out = prepareListings(FC, new Set([4]));
		const byId = new Map(out.features.map((f) => [Number(f.id), f.properties!]));
		assert.equal(byId.get(3)!.stack_n, 2);
		assert.equal(byId.get(4)!.stack_n, 2);
		assert.equal(byId.get(4)!.stack_rank, 0, 'The favorite heads the stack, so the stack dot is gold.');
		assert.equal(byId.get(3)!.stack_rank, 1);
		assert.equal(byId.get(1)!.stack_n, 1);
		assert.equal(byId.get(1)!.price_label, '$725K');
		assert.equal(byId.get(5)!.price_label, '');
		assert.equal(byId.get(4)!.fav, true);
		assert.deepEqual(stackIds(out, String(byId.get(3)!.stack_key)).sort(), [3, 4]);
	});

	it('show the count badge from PRICE_ZOOM only', () => {
		const specs = listingLayerSpecs(true, COLORS);
		for (const id of ['listings-stacks', 'listings-stack-count']) {
			assert.equal(specs.find((l) => l.id === id)!.minzoom, PRICE_ZOOM, id);
		}
	});

	it('hide each layer when the listing layer is off', () => {
		for (const l of listingLayerSpecs(false, COLORS)) assert.equal((l.layout as Record<string, unknown>).visibility, 'none');
	});
});
