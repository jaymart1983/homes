// Unit tests of the listing markers (stream S5): no clusters, dot sizes by zoom, price pills and stacks.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import {
	DOT_ICON_ZOOM,
	DOT_RADIUS_STOPS,
	isNewListing,
	LISTING_CLICK_LAYERS,
	LISTING_LAYERS,
	listingLayerSpecs,
	listingSource,
	MARKER,
	NEW_DAYS,
	parsePillId,
	PILL,
	pillId,
	pillRank,
	pillSize,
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

const TODAY = new Date(2026, 10, 17);

function point(id: number, lon: number, lat: number, price: number | null = 500000, listDate: string | null = '2026-01-02'): FeatureCollection['features'][number] {
	return { type: 'Feature', id, geometry: { type: 'Point', coordinates: [lon, lat] }, properties: { list_price: price, list_date: listDate } };
}

const FC: FeatureCollection = {
	type: 'FeatureCollection',
	features: [
		point(1, -111.9, 40.7, 725000, '2026-11-15'),
		point(2, -111.8, 40.6, 1150000),
		point(3, -111.7, 40.5, 640000),
		point(4, -111.7, 40.5, 410000),
		point(5, -111.6, 40.4, null)
	]
};

function spec(id: string) {
	return listingLayerSpecs(true, COLORS).find((l) => l.id === id)!;
}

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
		const dots = spec('listings-dots');
		assert.equal(dots.minzoom, undefined);
		const radius = (dots.paint as Record<string, unknown>)['circle-radius'];
		assert.deepEqual(radius, ['interpolate', ['linear'], ['zoom'], ...DOT_RADIUS_STOPS.flat()]);
		for (let i = 1; i < DOT_RADIUS_STOPS.length; i++) assert.ok(DOT_RADIUS_STOPS[i][1] > DOT_RADIUS_STOPS[i - 1][1]);
		const color = JSON.stringify((dots.paint as Record<string, unknown>)['circle-color']);
		assert.ok(color.includes(MARKER.red) && color.includes(MARKER.pink), 'Red dots, pink for viewed listings.');
		assert.equal((dots.paint as Record<string, unknown>)['circle-stroke-color'], MARKER.edge);
		assert.equal(dots.type, 'circle');
		assert.ok(!('text-field' in (dots.layout as object)), 'A dot has no label.');
	});

	it('hide under a pill from PRICE_ZOOM', () => {
		const opacity = JSON.stringify((spec('listings-dots').paint as Record<string, unknown>)['circle-opacity']);
		assert.ok(opacity.startsWith('["step",["zoom"],1,' + PRICE_ZOOM));
	});

	it('show a tiny icon for new listings and favorites below PRICE_ZOOM', () => {
		const icons = spec('listings-dot-icons');
		assert.equal(icons.minzoom, DOT_ICON_ZOOM);
		assert.equal(icons.maxzoom, PRICE_ZOOM);
		const out = prepareListings(FC, new Set([2]), new Set(), TODAY);
		const byId = new Map(out.features.map((f) => [Number(f.id), f.properties!]));
		assert.equal(byId.get(1)!.dot_icon, 'ld|n|r');
		assert.equal(byId.get(2)!.dot_icon, 'ld|f|r');
		assert.equal(byId.get(3)!.dot_icon, '');
	});
});

describe('price pills', () => {
	it('show for every listing from PRICE_ZOOM and may overlap', () => {
		const pill = spec('listings-price');
		assert.equal(PRICE_ZOOM, 11.5);
		assert.equal(pill.minzoom, PRICE_ZOOM);
		const layout = pill.layout as Record<string, unknown>;
		assert.equal(layout['icon-allow-overlap'], true);
		assert.equal(layout['icon-ignore-placement'], true);
		assert.deepEqual(layout['icon-image'], ['get', 'pill']);
		assert.equal(layout['icon-anchor'], 'bottom');
		assert.deepEqual(layout['symbol-sort-key'], ['get', 'rank']);
	});

	it('draw favorites, then new listings on top', () => {
		assert.ok(pillRank(true, 100000) > pillRank(false, 5000000, true));
		assert.ok(pillRank(false, 100000, true) > pillRank(false, 5000000));
		assert.ok(pillRank(false, 400000) > pillRank(false, 900000), 'A lower price draws above a higher price.');
	});

	it('use short prices with no dollar sign', () => {
		assert.equal(priceLabel(725000), '725K');
		assert.equal(priceLabel(999_499), '999K');
		assert.equal(priceLabel(999_500), '1M');
		assert.equal(priceLabel(1_050_000), '1.05M');
		assert.equal(priceLabel(1_150_000), '1.15M');
		assert.equal(priceLabel(12_500_000), '12.5M');
		assert.equal(priceLabel(null), '');
		assert.equal(priceLabel(0), '');
	});

	it('name each pill image by style, flags and text', () => {
		assert.equal(pillId('r', true, false, '729K'), 'lp|r|n||729K');
		assert.deepEqual(parsePillId('lp|p|nf||1.05M'), { style: 'p', isNew: true, fav: true, ai: false, emojis: [], tabs: [], label: '1.05M' });
		assert.equal(pillId('r', false, true, '750K', true, ['😍', '🙂']), 'lp|r|fa|😍,🙂|750K');
		assert.deepEqual(parsePillId('lp|r|fa|😍,🙂|750K')!.emojis, ['😍', '🙂']);
		assert.equal(parsePillId('lp|r|n|729K'), null);
		assert.equal(parsePillId('other'), null);
		assert.equal(parsePillId('lp|x||1M'), null);
	});

	it('add one File tab for each File, at most two, without a change of the other flags', () => {
		assert.equal(pillId('r', true, false, '750K', false, [], [188, 42, 300]), 'lp|r|nt188t42||750K');
		const p = parsePillId('lp|r|nft188t42|😍|750K')!;
		assert.deepEqual([p.isNew, p.fav, p.ai, p.tabs, p.emojis], [true, true, false, [188, 42], ['😍']]);
		const out = prepareListings(FC, new Set(), new Set(), TODAY, new Set(), new Map([[1, [188]]]));
		const one = out.features.find((f) => f.id === 1)!.properties!;
		assert.equal(one.pill, 'lp|r|nt188||725K');
		assert.equal(one.file_tabs, 1);
	});

	it('stack New above the price and make room for the icons', () => {
		const measure = (t: string) => t.length * 7;
		const plain = pillSize('750K', false, false, measure);
		const fav = pillSize('750K', false, true, measure);
		const fresh = pillSize('750K', true, false, measure);
		assert.equal(plain.body, PILL.line);
		assert.equal(fresh.body, PILL.twoLine);
		assert.ok(fav.w > plain.w);
		assert.ok(pillSize('750K', false, true, measure, 2).w > pillSize('750K', false, true, measure, 1).w);
		assert.equal(plain.h, plain.body + PILL.pointer);
	});
});

describe('new and viewed listings', () => {
	it('mark a listing new for NEW_DAYS after its list date', () => {
		assert.equal(NEW_DAYS, 7);
		assert.equal(isNewListing('2026-11-17', TODAY), true);
		assert.equal(isNewListing('2026-11-10', TODAY), true);
		assert.equal(isNewListing('2026-11-09', TODAY), false);
		assert.equal(isNewListing('2026-11-20', TODAY), false);
		assert.equal(isNewListing(null, TODAY), false);
		assert.equal(isNewListing('bad', TODAY), false);
	});

	it('draw a viewed listing pink', () => {
		const out = prepareListings(FC, new Set(), new Set([1]), TODAY);
		const p = out.features.find((f) => f.id === 1)!.properties!;
		assert.equal(p.viewed, true);
		assert.equal(p.style, 'p');
		assert.equal(p.pill, 'lp|p|n||725K');
	});
});

describe('stacks', () => {
	it('rank the listings of one point and put a favorite first', () => {
		const out = prepareListings(FC, new Set([4]), new Set(), TODAY);
		const byId = new Map(out.features.map((f) => [Number(f.id), f.properties!]));
		assert.equal(byId.get(3)!.stack_n, 2);
		assert.equal(byId.get(4)!.stack_n, 2);
		assert.equal(byId.get(4)!.stack_rank, 0, 'The favorite heads the stack.');
		assert.equal(byId.get(3)!.stack_rank, 1);
		assert.equal(byId.get(1)!.stack_n, 1);
		assert.equal(byId.get(1)!.price_label, '725K');
		assert.equal(byId.get(1)!.pill, 'lp|r|n||725K');
		assert.equal(byId.get(5)!.price_label, '');
		assert.equal(byId.get(5)!.pill, '');
		assert.equal(byId.get(4)!.fav, true);
		assert.deepEqual(stackIds(out, String(byId.get(3)!.stack_key)).sort(), [3, 4]);
	});

	it('show the count badge from PRICE_ZOOM only', () => {
		for (const id of ['listings-stacks', 'listings-stack-count']) assert.equal(spec(id).minzoom, PRICE_ZOOM, id);
	});

	it('hide each layer when the listing layer is off', () => {
		for (const l of listingLayerSpecs(false, COLORS)) assert.equal((l.layout as Record<string, unknown>).visibility, 'none');
	});
});
