// "Drive with me" geometry (owner, 2026-11-18): the direction of travel, the side of the road of each listing
// and the listings of the two side columns.
//
// - Positions are [lon, lat]. A local flat projection (meters east, meters north) around the car is exact
//   enough for a few blocks.
// - Heading: degrees clockwise from north, 0 to 360.
// - Side: the sign of the cross product of the heading unit vector and the vector from the car to the listing.
//   A positive sign is the left side. A listing dead ahead (within SIDE_EPS_M of the line) goes to the right side.
// Plain functions, no Svelte state. The unit tests load this module as plain TypeScript.
import type { FeatureCollection } from '../map/layers';

const EARTH_M = 6_371_008.8;

/** Above this speed (m/s) the GPS course of the phone is the heading. */
export const GPS_HEADING_MPS = 2;
/** Below this speed (m/s) the car is stopped. The map does not turn. The marker shows a dot only. */
export const MOVING_MPS = 1.5;
/** The course from fixes uses the newest fix and one of the last COURSE_FIXES fixes before it. */
export const COURSE_FIXES = 3;
/** The course from fixes looks back this far (meters) when it can. */
export const COURSE_M = 20;
/** A shorter chord than this (meters) gives no course. */
export const COURSE_MIN_M = 4;
/** About two blocks: the radius of the side stacks (meters). Owner, 2026-11-18: 120 m was too tight for wide lots. */
export const RADIUS_M = 250;
/** A listing more than this far behind the car (meters) leaves the stacks. */
export const BEHIND_M = 40;
/** A listing within this distance along the road (meters) is "abeam". Further ahead is "ahead". */
export const ABEAM_M = 20;
// A card more than BEHIND_M behind shows only while the hysteresis keeps it. It is "behind".
/** The cards that one side stack shows at a time. A swipe or a scroll shows the others. */
export const SIDE_VISIBLE = 4;
/** The most cards in one side stack. */
export const STACK_MAX = 12;
/** A listing closer than this (meters) to the line of travel is dead ahead or behind. It goes to the right side. */
export const SIDE_EPS_M = 0.5;
/** A card that drops out stays for this many more updates before a new card takes its place. */
export const KEEP_UPDATES = 2;

export type Side = 'left' | 'right';
export type Place = 'ahead' | 'abeam' | 'behind';

export interface Fix {
	lon: number;
	lat: number;
	/** Time in ms. */
	t: number;
	/** GPS speed in m/s, or null. */
	speed: number | null;
	/** GPS course in degrees, or null. */
	heading: number | null;
	/** Accuracy radius in meters, or null. */
	accuracy?: number | null;
}

export interface Course {
	/** The direction of travel in degrees. The last known heading while the car is stopped. Null before the first. */
	heading: number | null;
	/** True when the speed is MOVING_MPS or more. */
	moving: boolean;
	/** Speed in m/s, or null when it is not known. */
	speed: number | null;
}

function rad(d: number): number {
	return (d * Math.PI) / 180;
}

/** Normalize an angle to 0 (inclusive) to 360 (exclusive). */
export function norm360(deg: number): number {
	const d = deg % 360;
	return d < 0 ? d + 360 : d;
}

/** The offset [east, north] in meters from a to b. A flat projection around a. */
export function localOffset(a: [number, number], b: [number, number]): [number, number] {
	const x = rad(b[0] - a[0]) * Math.cos(rad(a[1])) * EARTH_M;
	const y = rad(b[1] - a[1]) * EARTH_M;
	return [x, y];
}

/** The flat distance in meters from a to b. */
export function flatM(a: [number, number], b: [number, number]): number {
	const [x, y] = localOffset(a, b);
	return Math.hypot(x, y);
}

/** The bearing in degrees from a to b, clockwise from north. */
export function bearingDeg(a: [number, number], b: [number, number]): number {
	const [x, y] = localOffset(a, b);
	return norm360((Math.atan2(x, y) * 180) / Math.PI);
}

function finite(v: number | null | undefined): v is number {
	return typeof v === 'number' && Number.isFinite(v);
}

/**
 * The direction of travel from the GPS fixes.
 * - Above GPS_HEADING_MPS with a GPS course: the GPS course.
 * - Else, while moving: the bearing from an earlier fix to the newest fix. The earlier fix is the newest fix that
 *   is COURSE_M or more back, within the last COURSE_FIXES fixes. Else the oldest of them, when the chord is
 *   COURSE_MIN_M or more.
 * - Stopped or no course: the last known heading stays.
 */
export class HeadingTracker {
	private fixes: Fix[] = [];
	private last: number | null = null;

	push(f: Fix): Course {
		const prev = this.fixes.at(-1);
		let speed: number | null = finite(f.speed) && f.speed >= 0 ? f.speed : null;
		if (speed === null && prev && f.t > prev.t) {
			const d = flatM([prev.lon, prev.lat], [f.lon, f.lat]);
			// GPS noise of a stopped phone moves the point a few meters. A move inside the accuracy is no move.
			const noise = finite(f.accuracy) ? f.accuracy * 0.5 : 0;
			speed = d <= noise ? 0 : d / ((f.t - prev.t) / 1000);
		}
		this.fixes.push(f);
		if (this.fixes.length > COURSE_FIXES + 1) this.fixes.shift();
		const moving = speed !== null && speed >= MOVING_MPS;
		if (moving) {
			const h = speed! > GPS_HEADING_MPS && finite(f.heading) ? norm360(f.heading) : this.chord();
			if (h !== null) this.last = h;
		}
		return { heading: this.last, moving, speed };
	}

	reset(): void {
		this.fixes = [];
		this.last = null;
	}

	private chord(): number | null {
		const n = this.fixes.length;
		if (n < 2) return null;
		const now: [number, number] = [this.fixes[n - 1].lon, this.fixes[n - 1].lat];
		let oldest: [number, number] | null = null;
		for (let k = n - 2; k >= Math.max(0, n - 1 - COURSE_FIXES); k--) {
			const p: [number, number] = [this.fixes[k].lon, this.fixes[k].lat];
			if (flatM(p, now) >= COURSE_M) return bearingDeg(p, now);
			oldest = p;
		}
		return oldest && flatM(oldest, now) >= COURSE_MIN_M ? bearingDeg(oldest, now) : null;
	}
}

export interface Relation {
	/** Meters along the direction of travel. Negative: behind. */
	along: number;
	/** Meters across the direction of travel. Positive: left. */
	cross: number;
	side: Side;
	distanceM: number;
}

/** Relate one point to the car at pos with the heading (degrees). */
export function relate(pos: [number, number], heading: number, point: [number, number]): Relation {
	const [vx, vy] = localOffset(pos, point);
	const hx = Math.sin(rad(heading));
	const hy = Math.cos(rad(heading));
	const along = hx * vx + hy * vy;
	const cross = hx * vy - hy * vx;
	return { along, cross, side: cross > SIDE_EPS_M ? 'left' : 'right', distanceM: Math.hypot(vx, vy) };
}

export interface SideHit extends Relation {
	id: number;
	/** The index of the feature in the collection. */
	index: number;
	place: Place;
}

/** Relate each point listing within maxM of the car. The map is keyed by listing id. */
export function relateAll(fc: FeatureCollection, pos: [number, number], heading: number, maxM = RADIUS_M * 2): Map<number, SideHit> {
	const out = new Map<number, SideHit>();
	fc.features.forEach((f, index) => {
		if (f.geometry?.type !== 'Point') return;
		const c = f.geometry.coordinates as [number, number];
		const id = Number(f.id ?? f.properties?.id);
		if (!Array.isArray(c) || !finite(c[0]) || !finite(c[1]) || !Number.isInteger(id)) return;
		// A quick box test first: about maxM in latitude.
		if (Math.abs(c[1] - pos[1]) * 111_000 > maxM) return;
		const r = relate(pos, heading, c);
		if (r.distanceM > maxM) return;
		out.set(id, { ...r, id, index, place: r.along > ABEAM_M ? 'ahead' : r.along < -BEHIND_M ? 'behind' : 'abeam' });
	});
	return out;
}

export interface Columns<T> {
	left: T[];
	right: T[];
}

/**
 * The listings of each column: within RADIUS_M, not more than BEHIND_M behind.
 * Ahead and abeam come before behind. Then the distance along the road, then the distance across it.
 */
export function pickSides(hits: Iterable<SideHit>, max = STACK_MAX): Columns<SideHit> {
	const all = [...hits].filter((h) => h.distanceM <= RADIUS_M && h.along >= -BEHIND_M);
	const behind = (h: SideHit) => (h.along < -ABEAM_M ? 1 : 0);
	all.sort((a, b) => behind(a) - behind(b) || Math.abs(a.along) - Math.abs(b.along) || Math.abs(a.cross) - Math.abs(b.cross) || a.id - b.id);
	return {
		left: all.filter((h) => h.side === 'left').slice(0, max),
		right: all.filter((h) => h.side === 'right').slice(0, max)
	};
}

export interface Slot {
	id: number;
	/** The number of updates in a row that did not want this card. */
	miss: number;
}

export const NO_COLUMNS: Columns<Slot> = { left: [], right: [] };

/**
 * Hysteresis of the columns. A card that the new update does not want stays for KEEP_UPDATES more updates.
 * A new card takes a free place only. A listing shows in one column at a time.
 * The cards keep the order of the wanted list. Kept cards that are not wanted come last.
 */
export function stabilize(prev: Columns<Slot>, want: Columns<number>, keep = KEEP_UPDATES, max = STACK_MAX): Columns<Slot> {
	const kept: Columns<Slot> = { left: [], right: [] };
	for (const s of ['left', 'right'] as const) {
		kept[s] = prev[s]
			.map((slot) => ({ id: slot.id, miss: want[s].includes(slot.id) ? 0 : slot.miss + 1 }))
			.filter((slot) => slot.miss <= keep);
	}
	const used = new Set([...kept.left, ...kept.right].map((s) => s.id));
	for (const s of ['left', 'right'] as const) {
		for (const id of want[s]) {
			if (kept[s].length >= max) break;
			if (used.has(id)) continue;
			kept[s].push({ id, miss: 0 });
			used.add(id);
		}
		const rank = (id: number) => {
			const i = want[s].indexOf(id);
			return i < 0 ? Number.MAX_SAFE_INTEGER : i;
		};
		kept[s].sort((a, b) => rank(a.id) - rank(b.id));
	}
	return kept;
}

/** The ids of the columns. */
export function columnIds(c: Columns<{ id: number }>): Columns<number> {
	return { left: c.left.map((h) => h.id), right: c.right.map((h) => h.id) };
}

/** No position: no hits. */
export const NO_HITS: ReadonlyMap<number, SideHit> = new Map();
