// "Drive with me" (MOB-01, proposal-data-first.md section 10.5): the nearest listings to the phone.
//
// The listing GeoJSON is already in the browser. These functions find the nearest listings in it.
// They send no request. The map filters apply before: the caller gives the filtered collection.
import type { Feature, FeatureCollection } from '../map/layers';
import { relate, type Side } from './sides';

export const NEAREST_COUNT = 4;
const EARTH_M = 6_371_008.8;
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

function rad(d: number): number {
	return (d * Math.PI) / 180;
}

/** Great-circle distance in meters between two points [lon, lat]. */
export function distanceM(a: [number, number], b: [number, number]): number {
	const dLat = rad(b[1] - a[1]);
	const dLon = rad(b[0] - a[0]);
	const h = Math.sin(dLat / 2) ** 2 + Math.cos(rad(a[1])) * Math.cos(rad(b[1])) * Math.sin(dLon / 2) ** 2;
	return 2 * EARTH_M * Math.asin(Math.min(1, Math.sqrt(h)));
}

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

/** Return the n nearest listings to the position [lon, lat], nearest first. Ties go by id. */
export function nearest(
	fc: FeatureCollection,
	pos: [number, number],
	marks: DriveMarks = NO_MARKS,
	today: string = new Date().toISOString().slice(0, 10),
	n: number = NEAREST_COUNT
): DriveCard[] {
	const best: { d: number; i: number; id: number }[] = [];
	fc.features.forEach((f, i) => {
		if (f.geometry?.type !== 'Point') return;
		const c = f.geometry.coordinates as [number, number];
		const id = Number(f.id ?? f.properties?.id);
		if (!Array.isArray(c) || !Number.isFinite(c[0]) || !Number.isFinite(c[1]) || !Number.isInteger(id)) return;
		const d = distanceM(pos, c);
		if (best.length === n && (d > best[n - 1].d || (d === best[n - 1].d && id > best[n - 1].id))) return;
		best.push({ d, i, id });
		best.sort((x, y) => x.d - y.d || x.id - y.id);
		if (best.length > n) best.pop();
	});
	return best.map(({ d, i, id }) => cardOf(fc.features[i], id, d, marks, today));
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

/** Add the side of the road to each card. heading: the direction of travel in degrees. */
export function withSides(cards: DriveCard[], pos: [number, number], heading: number): DriveCard[] {
	return cards.map((c) => ({ ...c, side: relate(pos, heading, [c.lon, c.lat]).side }));
}

/** Distance text in US units: feet below 0.1 mile, else miles with one decimal. */
export function distanceText(m: number): string {
	if (m < 0.1 * M_PER_MILE) return `${Math.round((m * FT_PER_M) / 10) * 10} ft`;
	return `${(m / M_PER_MILE).toFixed(1)} mi`;
}

/** Return the cards with a "new" mark that were not announced before. Add their ids to the announced set. */
export function toAnnounce(cards: DriveCard[], announced: Set<number>): DriveCard[] {
	const out = cards.filter((c) => c.mark === 'new' && !announced.has(c.id));
	for (const c of out) announced.add(c.id);
	return out;
}

/** Short spoken text for one new listing. */
export function spokenText(card: DriveCard): string {
	const parts = [card.side ? `New listing on the ${card.side}` : 'New listing nearby'];
	if (card.price !== null) parts.push(`${Math.round(card.price / 1000)} thousand dollars`);
	if (card.beds !== null) parts.push(`${card.beds} bedrooms`);
	parts.push(`${distanceText(card.distanceM).replace(' mi', ' miles').replace(' ft', ' feet')} away`);
	return parts.join(', ') + '.';
}
