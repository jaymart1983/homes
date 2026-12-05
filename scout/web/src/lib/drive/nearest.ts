// "Drive with me" (MOB-01, proposal-data-first.md section 10.5): the card data of the listings near the car.
//
// The listing GeoJSON is already in the browser. These functions read it. They send no request.
// The map filters apply before: the caller gives the filtered collection. ./sides.ts picks the listings.
// Owner, 2026-11-18: the drive mode has no voice. It speaks no alert.
import type { Feature } from '../map/layers';
import type { Side } from './sides';

const M_PER_MILE = 1609.344;
const FT_PER_M = 3.28084;

export type DriveMark = 'new' | 'price_change' | null;

export interface DriveMarks {
	new: Set<number>;
	priceChange: Set<number>;
}

export interface DriveCard {
	id: number;
	lon: number;
	lat: number;
	distanceM: number;
	address: string;
	price: number | null;
	beds: number | null;
	baths: number | null;
	sqft: number | null;
	daysOnMarket: number | null;
	mark: DriveMark;
	/** The side of the road relative to the direction of travel (./sides.ts). Absent before a side is known. */
	side?: Side;
}

export const NO_MARKS: DriveMarks = { new: new Set(), priceChange: new Set() };

function num(v: unknown): number | null {
	return typeof v === 'number' && Number.isFinite(v) ? v : null;
}

/** Days from the list date (YYYY-MM-DD) to today (YYYY-MM-DD). Null without a list date. */
export function daysOnMarket(listDate: unknown, today: string): number | null {
	if (typeof listDate !== 'string' || !/^\d{4}-\d{2}-\d{2}/.test(listDate)) return null;
	const days = Math.round((Date.parse(today.slice(0, 10)) - Date.parse(listDate.slice(0, 10))) / 86_400_000);
	return Number.isFinite(days) ? Math.max(0, days) : null;
}

export function markOf(id: number, marks: DriveMarks): DriveMark {
	if (marks.new.has(id)) return 'new';
	if (marks.priceChange.has(id)) return 'price_change';
	return null;
}

/** The card data of one point listing at the distance d (meters). */
export function cardOf(f: Feature, id: number, d: number, marks: DriveMarks = NO_MARKS, today: string = new Date().toISOString().slice(0, 10)): DriveCard {
	const p = f.properties ?? {};
	const c = f.geometry!.coordinates as [number, number];
	const street = [p.address_line, p.unit ? `#${p.unit}` : null].filter((x) => typeof x === 'string' && x).join(' ');
	const address = [street, typeof p.city === 'string' ? p.city : null].filter(Boolean).join(', ') || `Listing ${id}`;
	return {
		id,
		lon: c[0],
		lat: c[1],
		distanceM: d,
		address,
		price: num(p.list_price),
		beds: num(p.beds),
		baths: num(p.baths),
		sqft: num(p.sqft),
		daysOnMarket: daysOnMarket(p.list_date, today),
		mark: markOf(id, marks)
	};
}

/** Distance text in US units: feet below 0.1 mile, else miles with one decimal. */
export function distanceText(m: number): string {
	if (m < 0.1 * M_PER_MILE) return `${Math.round((m * FT_PER_M) / 10) * 10} ft`;
	return `${(m / M_PER_MILE).toFixed(1)} mi`;
}

/** Short facts for a narrow card, for example "3 bd · 2 ba · 1.8k sf". */
export function shortFacts(c: Pick<DriveCard, 'beds' | 'baths' | 'sqft'>): string {
	const sqft = c.sqft === null ? null : c.sqft >= 1000 ? `${(c.sqft / 1000).toFixed(1).replace(/\.0$/, '')}k sf` : `${c.sqft} sf`;
	return [c.beds !== null ? `${c.beds} bd` : null, c.baths !== null ? `${c.baths} ba` : null, sqft].filter(Boolean).join(' · ');
}
