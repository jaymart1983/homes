// Listing filters of the map (work package UI-01). The server model is ListingFilters in
// scout/scout/core/saved_search.py. Keep the rules of the two in step:
// - Out-of-band rows (in_band false), builder plans and the rows that a person rated down ("not for us" before)
//   show only when the filter includes them. A rating filter for down ratings shows them too.
// - A bound on price, beds, baths or size excludes a listing with no value for that field.
// - "Listed within N days" excludes a listing with no list date.
// - The home type filter is off when all types or no types are checked. A listing with no type counts as "other".
// - The open house filter keeps a listing with a future open house in the window. "weekend" is the coming
//   Saturday and Sunday (the current ones on a weekend). "next_7_days" is the next 7 days. Local time.
//   The GeoJSON field open_houses holds the future starts (open_house_at and the open_house events).
// - An area filter keeps a listing whose point is inside one of the areas (ids from the server).
// - near_live_m keeps a listing within that distance of a stored cluster of a "Live near" rule (AI-11b).
//   not_near_avoid_m removes a listing within that distance of a stored cluster of an "Avoid" rule.
//   The value 0 means inside the cluster. The distances come from GET /api/clusters/listing-distances.
import type { Feature, FeatureCollection } from '../map/layers/listings';
import { RATERS, type Rater } from './ratings';

/** The direction choices of the rating filter (2026-11-18). any: up or down. */
export type RatingFilter = 'any' | 'up' | 'down';
export const RATING_FILTERS: RatingFilter[] = ['any', 'up', 'down'];

export type Status = 'active' | 'coming_soon' | 'pending' | 'off_market' | 'sold' | 'unknown';
export const STATUSES: { id: Status; label: string }[] = [
	{ id: 'active', label: 'Active' },
	{ id: 'coming_soon', label: 'Coming soon' },
	{ id: 'pending', label: 'Pending' },
	{ id: 'off_market', label: 'Off market' },
	{ id: 'sold', label: 'Sold' },
	{ id: 'unknown', label: 'Unknown' }
];
/** Legacy rows have the status unknown. The default keeps them on the map. */
export const DEFAULT_STATUSES: Status[] = ['active', 'coming_soon', 'pending', 'unknown'];

/** The values of core.listing.property_type (owner, 2026-11-19: the "Home type" filter). */
export type PropertyType = 'single_family' | 'townhouse' | 'multi_family' | 'condo' | 'land' | 'manufactured' | 'other';
export const PROPERTY_TYPES: { id: PropertyType; label: string }[] = [
	{ id: 'single_family', label: 'Houses' },
	{ id: 'townhouse', label: 'Townhomes' },
	{ id: 'multi_family', label: 'Multi-family' },
	{ id: 'condo', label: 'Condos' },
	{ id: 'land', label: 'Lots/Land' },
	{ id: 'manufactured', label: 'Manufactured' },
	{ id: 'other', label: 'Other' }
];
const ALL_TYPES: PropertyType[] = PROPERTY_TYPES.map((t) => t.id);

/** The choices of the open house filter (2026-11-19). any: no filter. */
export type OpenHouse = 'any' | 'weekend' | 'next_7_days';
export const OPEN_HOUSES: { id: OpenHouse; label: string }[] = [
	{ id: 'any', label: 'Any' },
	{ id: 'weekend', label: 'This weekend' },
	{ id: 'next_7_days', label: 'Next 7 days' }
];

export interface ListingFilters {
	price_min: number | null;
	price_max: number | null;
	beds_min: number | null;
	baths_min: number | null;
	sqft_min: number | null;
	sqft_max: number | null;
	statuses: Status[];
	/**
	 * The home types to show. All or none: no type filter. A listing with no type passes only with "other".
	 * An old saved filter has no value. It gets all types.
	 */
	property_types: PropertyType[];
	listed_within_days: number | null;
	/** The open house window. An old saved filter has no value. It gets "any". */
	open_house: OpenHouse;
	area_ids: number[];
	include_builder_plans: boolean;
	include_out_of_band: boolean;
	include_dismissed: boolean;
	near_live_m: number | null;
	not_near_avoid_m: number | null;
	/**
	 * Web only: keep the listings that one of these rated (in the direction of `rating`).
	 * Empty: anyone. A saved search does not keep it. It replaces "Favorited by" (round 4).
	 */
	rated_by: Rater[];
	/** Web only: the direction of the rating filter. "any" with no rater: no rating filter. */
	rating: RatingFilter;
}

export const DEFAULT_FILTERS: ListingFilters = {
	price_min: null,
	price_max: null,
	beds_min: null,
	baths_min: null,
	sqft_min: null,
	sqft_max: null,
	statuses: [...DEFAULT_STATUSES],
	property_types: [...ALL_TYPES],
	listed_within_days: null,
	open_house: 'any',
	area_ids: [],
	include_builder_plans: false,
	include_out_of_band: false,
	include_dismissed: false,
	near_live_m: null,
	not_near_avoid_m: null,
	rated_by: [],
	rating: 'any'
};

const NUMBER_KEYS = ['price_min', 'price_max', 'beds_min', 'baths_min', 'sqft_min', 'sqft_max', 'listed_within_days'] as const;
/** Distance choices of the two cluster filters in meters. 0: inside the cluster. */
export const CLUSTER_DISTANCES = [0, 200, 400, 800];
const CLUSTER_KEYS = ['near_live_m', 'not_near_avoid_m'] as const;
const BOOL_KEYS = ['include_builder_plans', 'include_out_of_band', 'include_dismissed'] as const;
const STORAGE_KEY = 'scout.listing-filters';

function num(v: unknown): number | null {
	return typeof v === 'number' && Number.isFinite(v) && v >= 0 ? v : null;
}

/** Make a valid filter value from any input (browser storage, a saved search). Bad parts get the default. */
export function normalizeFilters(v: unknown): ListingFilters {
	const src = v && typeof v === 'object' ? (v as Record<string, unknown>) : {};
	const out: ListingFilters = { ...DEFAULT_FILTERS, statuses: [...DEFAULT_STATUSES], property_types: [...ALL_TYPES], area_ids: [], rated_by: [] };
	for (const k of NUMBER_KEYS) {
		const v = num(src[k]);
		// The server takes whole numbers for each field except baths.
		out[k] = v === null || k === 'baths_min' ? v : Math.round(v);
	}
	for (const k of BOOL_KEYS) out[k] = src[k] === true;
	for (const k of CLUSTER_KEYS) {
		const v = num(src[k]);
		out[k] = v === null ? null : Math.min(800, Math.round(v));
	}
	if (Array.isArray(src.statuses)) {
		const ok = STATUSES.map((s) => s.id).filter((s) => (src.statuses as unknown[]).includes(s));
		if (ok.length) out.statuses = ok;
	}
	// An empty list stays empty: the sheet shows no type checked. It filters nothing.
	if (Array.isArray(src.property_types)) out.property_types = ALL_TYPES.filter((t) => (src.property_types as unknown[]).includes(t));
	if (Array.isArray(src.area_ids)) {
		out.area_ids = [...new Set(src.area_ids.filter((x): x is number => Number.isInteger(x) && (x as number) > 0))].slice(0, 20);
	}
	if (Array.isArray(src.rated_by)) out.rated_by = RATERS.filter((w) => (src.rated_by as unknown[]).includes(w));
	if (RATING_FILTERS.includes(src.rating as RatingFilter)) out.rating = src.rating as RatingFilter;
	if (OPEN_HOUSES.some((o) => o.id === src.open_house)) out.open_house = src.open_house as OpenHouse;
	// A stored "Favorited by" filter (round 4) becomes a rating filter for up ratings.
	if (Array.isArray(src.favorited_by) && !Array.isArray(src.rated_by)) {
		out.rated_by = RATERS.filter((w) => (src.favorited_by as unknown[]).includes(w));
		if (out.rated_by.length) out.rating = 'up';
	}
	if (out.listed_within_days !== null && out.listed_within_days < 1) out.listed_within_days = null;
	if (out.price_min !== null && out.price_max !== null && out.price_min > out.price_max) out.price_max = null;
	if (out.sqft_min !== null && out.sqft_max !== null && out.sqft_min > out.sqft_max) out.sqft_max = null;
	return out;
}

export function loadFilters(): ListingFilters {
	try {
		return normalizeFilters(JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '{}'));
	} catch {
		return normalizeFilters({});
	}
}

export function saveFilters(f: ListingFilters): void {
	try {
		localStorage.setItem(STORAGE_KEY, JSON.stringify(f));
	} catch {
		// The filters apply to this page view only.
	}
}

/** Count the filter parts that differ from the default. The Filters chip shows this number. */
export function changedCount(f: ListingFilters): number {
	let n = 0;
	for (const k of NUMBER_KEYS) if (f[k] !== null) n++;
	for (const k of BOOL_KEYS) if (f[k]) n++;
	for (const k of CLUSTER_KEYS) if (f[k] !== null) n++;
	if (f.area_ids.length) n++;
	if (ratingFilterOn(f)) n++;
	const def = new Set(DEFAULT_STATUSES);
	if (f.statuses.length !== def.size || f.statuses.some((s) => !def.has(s))) n++;
	if (typeFilterOn(f)) n++;
	if (f.open_house !== 'any') n++;
	return n;
}

/** True when the home type filter is on: some types are checked, but not all. */
export function typeFilterOn(f: ListingFilters): boolean {
	const n = new Set(f.property_types).size;
	return n > 0 && n < ALL_TYPES.length;
}

/** True when the home type of a listing passes the filter. A listing with no type counts as "other". */
export function passesType(type: unknown, flt: ListingFilters): boolean {
	if (!typeFilterOn(flt)) return true;
	const t = typeof type === 'string' && (ALL_TYPES as string[]).includes(type) ? (type as PropertyType) : 'other';
	return flt.property_types.includes(t);
}

export interface FilterContext {
	/** Ids inside the selected areas. Null when the filter has no area. */
	areaIds: ReadonlySet<number> | null;
	/** Ids that a person rated down ("not for us" before). */
	dismissed: ReadonlySet<number>;
	/** Today as YYYY-MM-DD in the local time zone. */
	today: string;
	/** Distance in meters from a listing id to the nearest stored cluster of each intent. Null until loaded. */
	clusterDistances?: ClusterDistances | null;
	/** The rating of each rater on each listing (ratings.ts ratedBy). The old key name stays for the map page. */
	favoritedBy?: ReadonlyMap<number, ReadonlyMap<Rater, number>>;
}

export interface ClusterDistances {
	live_near: Readonly<Record<string, number>>;
	avoid: Readonly<Record<string, number>>;
}

export function isoDate(d: Date): string {
	const p = (n: number) => String(n).padStart(2, '0');
	return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

function daysBefore(today: string, days: number): string {
	const [y, m, d] = today.split('-').map(Number);
	return isoDate(new Date(y, m - 1, d - days));
}

function atLeast(v: unknown, min: number | null): boolean {
	return min === null || (typeof v === 'number' && Number.isFinite(v) && v >= min);
}

function atMost(v: unknown, max: number | null): boolean {
	return max === null || (typeof v === 'number' && Number.isFinite(v) && v <= max);
}

/** True when the rating filter is on: a rater is checked, or the direction is not "any". */
export function ratingFilterOn(f: ListingFilters): boolean {
	return f.rated_by.length > 0 || f.rating !== 'any';
}

/** True when the ratings of a listing pass the rating filter. No rater checked: anyone. */
export function passesRating(by: ReadonlyMap<Rater, number> | undefined, flt: ListingFilters): boolean {
	if (!ratingFilterOn(flt)) return true;
	if (!by) return false;
	const raters = flt.rated_by.length ? flt.rated_by : RATERS;
	return raters.some((r) => {
		const v = by.get(r);
		if (v === undefined) return false;
		return flt.rating === 'any' || (flt.rating === 'up' ? v > 0 : v < 0);
	});
}

/**
 * Return the window of an open house choice as [start, end) in milliseconds. Null for "any".
 * "weekend": Saturday 00:00 to Monday 00:00 local time. On a Saturday or a Sunday it is the current weekend.
 * The start is never before now.
 */
export function openHouseWindow(choice: OpenHouse, now: Date): [number, number] | null {
	const t = now.getTime();
	if (choice === 'next_7_days') return [t, t + 7 * 86_400_000];
	if (choice !== 'weekend') return null;
	// getDay(): Sunday is 0 and Saturday is 6.
	const toSaturday = now.getDay() === 0 ? -1 : 6 - now.getDay();
	const saturday = new Date(now.getFullYear(), now.getMonth(), now.getDate() + toSaturday);
	const monday = new Date(saturday.getFullYear(), saturday.getMonth(), saturday.getDate() + 2);
	return [Math.max(t, saturday.getTime()), monday.getTime()];
}

/** True when an open house of the listing starts in the window. No window: true. */
export function passesOpenHouse(p: Record<string, unknown>, win: [number, number] | null): boolean {
	if (win === null) return true;
	const starts: unknown[] = [...(Array.isArray(p.open_houses) ? p.open_houses : []), p.open_house_at];
	return starts.some((s) => {
		const ms = typeof s === 'string' ? Date.parse(s) : NaN;
		return ms >= win[0] && ms < win[1];
	});
}

/** True when the listing passes each filter part. openWin: the open house window (openHouseWindow). */
export function passes(
	f: Feature,
	flt: ListingFilters,
	ctx: FilterContext,
	firstDay: string | null,
	openWin: [number, number] | null = null
): boolean {
	const p = f.properties ?? {};
	const id = Number(f.id ?? p.id);
	if (!flt.include_out_of_band && p.in_band === false) return false;
	if (!flt.include_builder_plans && p.is_builder_plan === true) return false;
	// A rating filter that asks for down ratings shows the rows that a person rated down.
	const wantsDown = ratingFilterOn(flt) && flt.rating !== 'up';
	if (!flt.include_dismissed && !wantsDown && ctx.dismissed.has(id)) return false;
	const status = typeof p.status === 'string' ? (p.status as Status) : 'unknown';
	if (!flt.statuses.includes(status)) return false;
	if (!passesType(p.property_type, flt)) return false;
	if (!atLeast(p.list_price, flt.price_min) || !atMost(p.list_price, flt.price_max)) return false;
	if (!atLeast(p.beds, flt.beds_min) || !atLeast(p.baths, flt.baths_min)) return false;
	if (!atLeast(p.sqft, flt.sqft_min) || !atMost(p.sqft, flt.sqft_max)) return false;
	if (firstDay !== null && !(typeof p.list_date === 'string' && p.list_date.slice(0, 10) >= firstDay)) return false;
	if (!passesOpenHouse(p, openWin)) return false;
	if (ctx.areaIds !== null && !ctx.areaIds.has(id)) return false;
	if (!passesRating(ctx.favoritedBy?.get(id), flt)) return false;
	if (flt.near_live_m !== null) {
		// No listing passes before the distances arrive.
		const d = ctx.clusterDistances?.live_near[String(id)];
		if (d === undefined || d > flt.near_live_m) return false;
	}
	if (flt.not_near_avoid_m !== null) {
		const d = ctx.clusterDistances?.avoid[String(id)];
		if (d !== undefined && d <= flt.not_near_avoid_m) return false;
	}
	return true;
}

/** The filters of a saved search: the server model has no rating filter. */
export function serverFilters(f: ListingFilters): Omit<ListingFilters, 'rated_by' | 'rating'> {
	// eslint-disable-next-line @typescript-eslint/no-unused-vars
	const { rated_by, rating, ...rest } = f;
	return rest;
}

/** Return the listings that pass the filters. */
export function applyFilters(fc: FeatureCollection, flt: ListingFilters, ctx: FilterContext): FeatureCollection {
	const firstDay = flt.listed_within_days === null ? null : daysBefore(ctx.today, flt.listed_within_days);
	const openWin = openHouseWindow(flt.open_house, new Date());
	return { type: 'FeatureCollection', features: fc.features.filter((f) => passes(f, flt, ctx, firstDay, openWin)) };
}

/** Count the rows that only the default hides: out of band and builder plans (for the notes on the map). */
export function hiddenByDefault(fc: FeatureCollection): { outOfBand: number; builderPlans: number } {
	let outOfBand = 0;
	let builderPlans = 0;
	for (const f of fc.features) {
		if (f.properties?.in_band === false) outOfBand++;
		if (f.properties?.is_builder_plan === true) builderPlans++;
	}
	return { outOfBand, builderPlans };
}
