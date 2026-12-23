// Plain text of the listing panel and of the photo overlay data column (./ListingHead.svelte, ./ListingFacts.svelte).
// Each function returns plain text. No function returns HTML.
import { count } from '../format';

/** Return the text of a value, or '' for null, undefined and ''. */
export function text(v: unknown): string {
	return v === null || v === undefined || v === '' ? '' : String(v);
}

/** The facts line: beds, baths, sq ft, lot, year built and property type. */
export function factList(l: Record<string, unknown>): string[] {
	return [
		count(l.beds, 'beds'),
		count(l.baths, 'baths'),
		count(l.sqft, 'sq ft'),
		count(l.lot_sqft, 'sq ft lot'),
		l.year_built ? `Built ${text(l.year_built)}` : null,
		text(l.property_type).replace('_', ' ') || null
	].filter((x): x is string => !!x);
}

/** The days since the list date, or null with no valid date. */
export function daysOnMarket(listDate: unknown, now = Date.now()): number | null {
	if (typeof listDate !== 'string') return null;
	const d = new Date(`${listDate.slice(0, 10)}T00:00:00`);
	if (Number.isNaN(d.getTime())) return null;
	return Math.max(0, Math.floor((now - d.getTime()) / 86_400_000));
}

/** A short title for a new File: the address, the unit and the city. */
export function shortTitle(l: Record<string, unknown>): string {
	return [text(l.address_line), l.unit ? `Unit ${text(l.unit)}` : '', text(l.city)].filter(Boolean).join(', ');
}
