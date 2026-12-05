// Unit tests of the "Drive with me" geometry (owner, 2026-11-18): heading smoothing, the side of the road,
// the 1-block selection, the column hysteresis and the drive map padding.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { driveInsets } from '../../src/lib/drive/layout.ts';
import { cardOf, shortFacts } from '../../src/lib/drive/nearest.ts';
import {
	bearingDeg,
	columnIds,
	HeadingTracker,
	NO_COLUMNS,
	pickSides,
	relate,
	relateAll,
	stabilize,
	type Fix
} from '../../src/lib/drive/sides.ts';
import type { FeatureCollection } from '../../src/lib/map/layers.ts';

const O: [number, number] = [-111.9, 40.76];
const M_LAT = 111_194.93;
const M_LON = M_LAT * Math.cos((O[1] * Math.PI) / 180);

/** The point east and north of O, in meters. */
function at(east: number, north: number): [number, number] {
	return [O[0] + east / M_LON, O[1] + north / M_LAT];
}

function fix(east: number, north: number, t: number, extra: Partial<Fix> = {}): Fix {
	const [lon, lat] = at(east, north);
	return { lon, lat, t: t * 1000, speed: null, heading: null, accuracy: 5, ...extra };
}

function near(a: number, b: number, tol = 1.5): void {
	const d = Math.abs(((a - b + 540) % 360) - 180);
	assert.ok(d <= tol, `${a} is not near ${b}`);
}

function listings(points: { id: number; east: number; north: number }[]): FeatureCollection {
	return {
		type: 'FeatureCollection',
		features: points.map((p) => ({
			type: 'Feature',
			id: p.id,
			geometry: { type: 'Point', coordinates: at(p.east, p.north) },
			properties: { address_line: `${p.id} Main St`, list_price: 500_000, beds: 3, baths: 2, sqft: 1800 }
		}))
	} as FeatureCollection;
}

describe('bearings', () => {
	it('gives the compass bearing between two points', () => {
		near(bearingDeg(O, at(0, 100)), 0);
		near(bearingDeg(O, at(100, 0)), 90);
		near(bearingDeg(O, at(0, -100)), 180);
		near(bearingDeg(O, at(-100, 0)), 270);
		near(bearingDeg(O, at(100, 100)), 45);
	});
});

describe('heading smoothing', () => {
	it('uses the GPS course above 2 m/s', () => {
		const t = new HeadingTracker();
		t.push(fix(0, 0, 0, { speed: 10, heading: 80 }));
		const c = t.push(fix(0, 10, 1, { speed: 10, heading: 80 }));
		assert.equal(c.heading, 80);
		assert.equal(c.moving, true);
	});

	it('uses the bearing between fixes when the GPS gives no course', () => {
		const t = new HeadingTracker();
		assert.equal(t.push(fix(0, 0, 0)).heading, null);
		const c = t.push(fix(10, 0, 1));
		near(c.heading!, 90);
		assert.equal(c.moving, true);
	});

	it('uses the bearing between fixes below 2 m/s, also with a GPS course', () => {
		const t = new HeadingTracker();
		t.push(fix(0, 0, 0, { speed: 1.8, heading: 10 }));
		t.push(fix(0, 0, 1, { speed: 1.8, heading: 10 }));
		const c = t.push(fix(5, 0, 4, { speed: 1.8, heading: 10 }));
		near(c.heading!, 90);
	});

	it('smooths over the last 3 fixes and 20 m, so one noisy fix does not swing the heading', () => {
		const t = new HeadingTracker();
		t.push(fix(0, 0, 0));
		t.push(fix(8, 0, 1));
		t.push(fix(16, 0, 2));
		// A sideways jump of 3 m. The chord from 3 fixes back keeps the heading near east.
		const c = t.push(fix(24, 3, 3));
		assert.ok(Math.abs(c.heading! - 90) < 8, `heading ${c.heading}`);
		// A plain fix-to-fix bearing would be about 69 degrees.
		assert.ok(Math.abs(bearingDeg(at(16, 0), at(24, 3)) - 90) > 15);
	});

	it('follows a turn within a few fixes', () => {
		const t = new HeadingTracker();
		let c = t.push(fix(0, 0, 0));
		for (let i = 1; i <= 4; i++) c = t.push(fix(0, 15 * i, i));
		near(c.heading!, 0);
		// Turn right at (0, 60). Then east.
		for (let i = 1; i <= 3; i++) c = t.push(fix(15 * i, 60, 4 + i));
		near(c.heading!, 90, 3);
	});

	it('holds the last heading while stopped', () => {
		const t = new HeadingTracker();
		t.push(fix(0, 0, 0));
		t.push(fix(0, 15, 1));
		near(t.push(fix(0, 30, 2)).heading!, 0);
		// Stopped: GPS noise of 2 m with an accuracy of 5 m, and a GPS speed of 0.
		let c = t.push(fix(2, 31, 3));
		assert.equal(c.moving, false);
		near(c.heading!, 0);
		c = t.push(fix(1, 29, 4, { speed: 0, heading: 250 }));
		assert.equal(c.moving, false);
		near(c.heading!, 0);
	});
});

describe('left and right', () => {
	it('puts a listing on the left or the right of the direction of travel', () => {
		// Heading north: west is left, east is right.
		assert.equal(relate(O, 0, at(-20, 30)).side, 'left');
		assert.equal(relate(O, 0, at(20, 30)).side, 'right');
		// Heading east: north is left, south is right.
		assert.equal(relate(O, 90, at(30, 20)).side, 'left');
		assert.equal(relate(O, 90, at(30, -20)).side, 'right');
		// Heading south-west.
		assert.equal(relate(O, 225, at(-30, 0)).side, 'right');
		assert.equal(relate(O, 225, at(0, -30)).side, 'left');
		// A listing on the line of travel goes to the right side, also with rounding noise.
		assert.equal(relate(O, 90, at(50, 0)).side, 'right');
		assert.equal(relate(O, 90, at(50, 0.3)).side, 'right');
		assert.equal(relate(O, 90, at(50, 1)).side, 'left');
	});

	it('gives the distance along and across the road', () => {
		const r = relate(O, 90, at(50, 20));
		assert.ok(Math.abs(r.along - 50) < 0.5);
		assert.ok(Math.abs(r.cross - 20) < 0.5);
		assert.ok(relate(O, 90, at(-40, 20)).along < -39);
	});

	it('changes the side of a listing after a turn', () => {
		// The listing is north-east of the car.
		const p = at(30, 30);
		assert.equal(relate(O, 0, p).side, 'right');
		// After a right turn (now east) the same listing is on the left.
		assert.equal(relate(O, 90, p).side, 'left');
		// After a left turn (now west) it is behind and on the right.
		const r = relate(O, 270, p);
		assert.equal(r.side, 'right');
		assert.ok(r.along < 0);
	});

	it('keeps the sides with the held heading while stopped', () => {
		const t = new HeadingTracker();
		t.push(fix(0, 0, 0));
		t.push(fix(15, 0, 1));
		t.push(fix(16, 1, 4));
		const c = t.push(fix(15, 0, 5));
		assert.equal(c.moving, false);
		// Heading east is held: north stays left.
		assert.equal(relate(at(15, 0), c.heading!, at(30, 20)).side, 'left');
	});

	it('gives the card data and short facts for a narrow card', () => {
		const fc = listings([{ id: 1, east: 20, north: 15 }]);
		const card = cardOf(fc.features[0], 1, 25, { new: new Set([1]), priceChange: new Set() });
		assert.equal(card.mark, 'new');
		assert.equal(card.address, '1 Main St');
		assert.equal(shortFacts(card), '3 bd · 2 ba · 1.8k sf');
		assert.equal(shortFacts({ beds: 4, baths: null, sqft: 950 }), '4 bd · 950 sf');
	});
});

describe('the 2-block selection', () => {
	const fc = listings([
		{ id: 1, east: 50, north: 15 }, // ahead left
		{ id: 2, east: 5, north: 20 }, // abeam left
		{ id: 3, east: 100, north: 18 }, // ahead left
		{ id: 4, east: 60, north: -18 }, // ahead right
		{ id: 5, east: -25, north: -18 }, // a little behind, right
		{ id: 6, east: -45, north: 15 }, // 45 m behind: out
		{ id: 7, east: 260, north: 15 }, // over 250 m: out
		{ id: 11, east: 200, north: 20 }, // 200 m ahead left: in
		{ id: 8, east: 70, north: 15 }, // ahead left
		{ id: 9, east: 90, north: 15 }, // ahead left
		{ id: 10, east: 0, north: -300 } // far: out
	]);

	it('keeps each listing within about 250 m and not more than 40 m behind, nearest along the road first', () => {
		const hits = relateAll(fc, O, 90);
		const cols = pickSides(hits.values());
		assert.deepEqual(columnIds(cols), { left: [2, 1, 8, 9, 3, 11], right: [4, 5] });
		assert.equal(cols.left[0].place, 'abeam');
		assert.equal(cols.left[1].place, 'ahead');
		assert.equal(cols.right[1].place, 'abeam');
	});

	it('puts a listing behind the car after the listings ahead and abeam', () => {
		const two = listings([
			{ id: 1, east: -25, north: 10 },
			{ id: 2, east: 60, north: 10 }
		]);
		assert.deepEqual(columnIds(pickSides(relateAll(two, O, 90).values())).left, [2, 1]);
	});

	it('breaks a tie along the road by the distance across it', () => {
		const two = listings([
			{ id: 1, east: 30, north: 30 },
			{ id: 2, east: 30, north: 12 }
		]);
		assert.deepEqual(columnIds(pickSides(relateAll(two, O, 90).values())).left, [2, 1]);
	});

	it('swaps the columns when the car turns around', () => {
		const back = columnIds(pickSides(relateAll(fc, O, 270).values()));
		assert.ok(back.right.includes(2));
		assert.ok(back.left.includes(5));
		assert.ok(!back.left.includes(1), 'listing 1 is 50 m behind after the turn');
	});
});

describe('column hysteresis', () => {
	it('keeps a card for 2 updates before a new card takes its place', () => {
		// A full stack of 4: a new card waits for a free place.
		let c = stabilize(NO_COLUMNS, { left: [1, 2, 3, 4], right: [] }, 2, 4);
		assert.deepEqual(columnIds(c).left, [1, 2, 3, 4]);
		// Listing 5 replaces 1. Listing 1 stays for 2 updates.
		c = stabilize(c, { left: [2, 3, 4, 5], right: [] }, 2, 4);
		assert.deepEqual(columnIds(c).left, [2, 3, 4, 1]);
		c = stabilize(c, { left: [2, 3, 4, 5], right: [] }, 2, 4);
		assert.deepEqual(columnIds(c).left, [2, 3, 4, 1]);
		c = stabilize(c, { left: [2, 3, 4, 5], right: [] }, 2, 4);
		assert.deepEqual(columnIds(c).left, [2, 3, 4, 5]);
	});

	it('adds a new card at once when the stack has room, and keeps the old one for 2 updates', () => {
		let c = stabilize(NO_COLUMNS, { left: [1, 2, 3, 4], right: [] });
		c = stabilize(c, { left: [2, 3, 4, 5], right: [] });
		assert.deepEqual(columnIds(c).left, [2, 3, 4, 5, 1]);
	});

	it('keeps a card that comes back within 2 updates', () => {
		let c = stabilize(NO_COLUMNS, { left: [1, 2], right: [] });
		c = stabilize(c, { left: [2], right: [] });
		c = stabilize(c, { left: [1, 2], right: [] });
		assert.deepEqual(c.left, [
			{ id: 1, miss: 0 },
			{ id: 2, miss: 0 }
		]);
	});

	it('fills a free place at once and shows a listing in one column only', () => {
		let c = stabilize(NO_COLUMNS, { left: [1], right: [7] });
		// After a turn, 1 is on the right. It moves after the left column lets it go.
		c = stabilize(c, { left: [], right: [1, 7] });
		assert.deepEqual(columnIds(c), { left: [1], right: [7] });
		c = stabilize(c, { left: [], right: [1, 7] });
		c = stabilize(c, { left: [], right: [1, 7] });
		assert.deepEqual(columnIds(c), { left: [], right: [1, 7] });
	});
});

describe('drive map padding', () => {
	it('puts the car in the middle of the free width and at about 62 % of the free height', () => {
		const p = driveInsets(1280, 800, 64);
		assert.equal(p.left, 320);
		assert.equal(p.right, 320);
		const carY = (p.top + 800 - p.bottom) / 2;
		const share = (carY - 60) / (800 - 64 - 60);
		assert.ok(share > 0.6 && share < 0.65, `share ${share}`);
	});

	it('uses the full width on a phone, above the strips', () => {
		const p = driveInsets(375, 812, 300);
		assert.equal(p.left, 0);
		assert.equal(p.right, 0);
		assert.equal(p.bottom, 300);
		const carY = (p.top + 812 - p.bottom) / 2;
		const share = (carY - 60) / (812 - 300 - 60);
		assert.ok(share > 0.6 && share < 0.65, `share ${share}`);
	});
});
