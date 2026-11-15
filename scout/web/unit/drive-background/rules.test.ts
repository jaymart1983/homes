// Unit tests of the background drive mode rules (OPT-DRIVE). The tests send no request.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { distanceMeters, featureId, featurePoint, nearestListings } from '../../src/lib/drive-background/geo.ts';
import {
	AlertGate,
	DEFAULT_RULES,
	defaultEligible,
	distanceText,
	markOf,
	noticeFor,
	priceShort
} from '../../src/lib/drive-background/rules.ts';
import { ACTIVITY_STATE_MAX_BYTES, ActivityThrottle, buildActivityState, stateBytes } from '../../src/lib/drive-background/activity.ts';
import type { ListingFeature, NearbyListing } from '../../src/lib/drive-background/types.ts';

const SLC = { lat: 40.7608, lon: -111.891 };
const NOW = Date.parse('2026-11-14T18:00:00Z');
const M_PER_DEG_LAT = 111_194.93;

function feature(id: number, dNorthM: number, props: Record<string, unknown> = {}): ListingFeature {
	return {
		type: 'Feature',
		id,
		geometry: { type: 'Point', coordinates: [SLC.lon, SLC.lat + dNorthM / M_PER_DEG_LAT] },
		properties: { status: 'active', list_price: 500_000, beds: 3, baths: 2, sqft: 1850, address_line: `${id} Main St`, city: 'Salt Lake City', ...props }
	};
}

function nearby(id: number, distanceM: number, mark: NearbyListing['mark'] = null): NearbyListing {
	return { id, lat: 0, lon: 0, distanceM, price: 625_000, beds: 3, baths: 2, sqft: 1850, address: `${id} Main St`, city: 'Lehi', mark };
}

const NEAREST = {
	limit: 4,
	maxDistanceM: 5_000,
	eligible: defaultEligible,
	markOf: (p: Record<string, unknown>, n: number) => markOf(p, n),
	nowMs: NOW
};

describe('geo', () => {
	it('gives about 111.19 km for one degree of latitude', () => {
		assert.ok(Math.abs(distanceMeters(40, -111, 41, -111) - M_PER_DEG_LAT) < 1);
	});

	it('gives 0 for the same point', () => {
		assert.equal(distanceMeters(SLC.lat, SLC.lon, SLC.lat, SLC.lon), 0);
	});

	it('refuses a geometry that is not a valid point', () => {
		assert.equal(featurePoint({ type: 'Feature', geometry: null, properties: {} }), null);
		assert.equal(featurePoint({ type: 'Feature', geometry: { type: 'LineString', coordinates: [] }, properties: {} }), null);
		assert.equal(featurePoint({ type: 'Feature', geometry: { type: 'Point', coordinates: [200, 10] }, properties: {} }), null);
		assert.equal(featurePoint({ type: 'Feature', geometry: { type: 'Point', coordinates: ['1', 2] }, properties: {} }), null);
	});

	it('reads the listing ID from id or properties.id', () => {
		assert.equal(featureId({ type: 'Feature', id: 7, geometry: null, properties: {} }), 7);
		assert.equal(featureId({ type: 'Feature', id: '8', geometry: null, properties: {} }), 8);
		assert.equal(featureId({ type: 'Feature', geometry: null, properties: { id: 9 } }), 9);
		assert.equal(featureId({ type: 'Feature', id: 'x', geometry: null, properties: {} }), null);
		assert.equal(featureId({ type: 'Feature', id: -1, geometry: null, properties: {} }), null);
	});

	it('returns the 4 nearest eligible listings, nearest first', () => {
		const features = [
			feature(1, 900),
			feature(2, 100),
			feature(3, 300, { in_band: false }),
			feature(4, 200, { is_builder_plan: true }),
			feature(5, 50, { status: 'sold' }),
			feature(6, 400),
			feature(7, 600),
			feature(8, 700),
			feature(9, 9_000)
		];
		const out = nearestListings(features, SLC, NEAREST);
		assert.deepEqual(out.map((n) => n.id), [2, 6, 7, 8]);
		assert.ok(Math.abs(out[0].distanceM - 100) < 0.5);
	});

	it('sorts equal distances by listing ID', () => {
		const out = nearestListings([feature(12, 100), feature(11, 100)], SLC, NEAREST);
		assert.deepEqual(out.map((n) => n.id), [11, 12]);
	});

	it('gives a null price when price_known is false', () => {
		const [n] = nearestListings([feature(1, 10, { price_known: false })], SLC, NEAREST);
		assert.equal(n.price, null);
	});

	it('returns nothing for limit 0', () => {
		assert.deepEqual(nearestListings([feature(1, 10)], SLC, { ...NEAREST, limit: 0 }), []);
	});
});

describe('rules', () => {
	it('keeps a row with no status eligible and refuses pending', () => {
		assert.equal(defaultEligible({}), true);
		assert.equal(defaultEligible({ status: 'unknown', in_band: null }), true);
		assert.equal(defaultEligible({ status: 'pending' }), false);
		assert.equal(defaultEligible({ status: 'off_market' }), false);
	});

	it('gives the server mark priority over the list date', () => {
		assert.equal(markOf({ drive_mark: 'price_change', list_date: '2026-11-13' }, NOW), 'price_change');
	});

	it('marks a listing as new for 7 days after the list date', () => {
		assert.equal(markOf({ list_date: '2026-11-08' }, NOW), 'new');
		assert.equal(markOf({ list_date: '2026-11-06' }, NOW), null);
		assert.equal(markOf({ list_date: '2026-12-01' }, NOW), null);
		assert.equal(markOf({ list_date: 'soon' }, NOW), null);
		assert.equal(markOf({}, NOW), null);
	});

	it('writes distances in feet and miles', () => {
		assert.equal(distanceText(10), '50 ft');
		assert.equal(distanceText(100), '350 ft');
		assert.equal(distanceText(1609.344 * 0.42), '0.4 mi');
		assert.equal(distanceText(1609.344 * 12.4), '12 mi');
		assert.equal(distanceText(Number.NaN), '');
	});

	it('writes short prices', () => {
		assert.equal(priceShort(625_000), '$625k');
		assert.equal(priceShort(1_250_000), '$1.25M');
		assert.equal(priceShort(2_000_000), '$2M');
		assert.equal(priceShort(null), 'Price unknown');
	});

	it('makes a plain-text notice with the deep link path', () => {
		const n = noticeFor(nearby(42, 300, 'new'));
		assert.equal(n.title, 'New listing 0.2 mi away');
		assert.equal(n.path, '/l/42');
		assert.equal(n.body, '$625,000. 3 bd 2 ba 1,850 sqft. 42 Main St, Lehi');
		assert.ok(!/[<>]/.test(n.title + n.body));
	});
});

describe('AlertGate', () => {
	it('alerts only for a marked listing inside the alert radius by default', () => {
		const gate = new AlertGate({ ...DEFAULT_RULES });
		assert.equal(gate.consider([nearby(1, 100), nearby(2, 1_000, 'new')], NOW), null);
		assert.equal(gate.consider([nearby(3, 700, 'price_change')], NOW)?.id, 3);
	});

	it('alerts for an unmarked listing with alertOn "any"', () => {
		const gate = new AlertGate({ ...DEFAULT_RULES, alertOn: 'any' });
		assert.equal(gate.consider([nearby(1, 100)], NOW)?.id, 1);
	});

	it('puts a marked listing before a nearer unmarked listing', () => {
		const gate = new AlertGate({ ...DEFAULT_RULES, alertOn: 'any' });
		assert.equal(gate.consider([nearby(1, 50), nearby(2, 500, 'new')], NOW)?.id, 2);
	});

	it('alerts once for each listing in one session', () => {
		const gate = new AlertGate({ ...DEFAULT_RULES });
		assert.equal(gate.consider([nearby(1, 100, 'new')], NOW)?.id, 1);
		assert.equal(gate.consider([nearby(1, 100, 'new')], NOW + 120_000), null);
	});

	it('keeps 60 seconds between two alerts and keeps the waiting listing as a candidate', () => {
		const gate = new AlertGate({ ...DEFAULT_RULES });
		assert.equal(gate.consider([nearby(1, 100, 'new')], NOW)?.id, 1);
		assert.equal(gate.consider([nearby(2, 100, 'new')], NOW + 59_999), null);
		assert.equal(gate.consider([nearby(2, 100, 'new')], NOW + 60_000)?.id, 2);
		assert.equal(gate.alertCount, 2);
	});

	it('gives no alert for a listing marked as seen at the start', () => {
		const gate = new AlertGate({ ...DEFAULT_RULES });
		gate.markSeen([1]);
		assert.equal(gate.consider([nearby(1, 100, 'new')], NOW), null);
	});

	it('stops at the session maximum', () => {
		const gate = new AlertGate({ ...DEFAULT_RULES, maxAlertsPerSession: 2, alertMinIntervalMs: 0 });
		assert.ok(gate.consider([nearby(1, 10, 'new')], NOW));
		assert.ok(gate.consider([nearby(2, 10, 'new')], NOW));
		assert.equal(gate.consider([nearby(3, 10, 'new')], NOW), null);
	});
});

describe('Live Activity state', () => {
	it('keeps 3 items and counts the listings inside the alert radius', () => {
		const s = buildActivityState([nearby(1, 100, 'new'), nearby(2, 500, 'price_change'), nearby(3, 900), nearby(4, 1200)], 800, NOW);
		assert.equal(s.items.length, 3);
		assert.equal(s.nearbyCount, 2);
		assert.equal(s.updatedAt, Math.floor(NOW / 1000));
		assert.deepEqual(s.items[0], { id: 1, price: '$625k', facts: '3 bd 2 ba', distance: '350 ft', mark: 'new' });
		assert.equal(s.items[1].mark, 'price');
		assert.equal(s.items[2].mark, '');
	});

	it('stays below the size limit with long values', () => {
		const long = { ...nearby(999_999_999, 123_456), price: 999_999_999_999, beds: 123_456_789, baths: 123_456.75 };
		const s = buildActivityState([long, long, long, long], 800, NOW);
		assert.ok(stateBytes(s) < ACTIVITY_STATE_MAX_BYTES);
		assert.ok(s.items.every((i) => i.price.length <= 24 && i.facts.length <= 24 && i.distance.length <= 24));
	});

	it('throttles the updates and skips an unchanged state', () => {
		const t = new ActivityThrottle(15_000);
		const a = buildActivityState([nearby(1, 100)], 800, NOW);
		const b = buildActivityState([nearby(2, 100)], 800, NOW);
		assert.equal(t.shouldSend(a, NOW), true);
		assert.equal(t.shouldSend({ ...a, updatedAt: a.updatedAt + 5 }, NOW + 20_000), false);
		assert.equal(t.shouldSend(b, NOW + 10_000), false);
		assert.equal(t.shouldSend(b, NOW + 15_000), true);
	});
});
