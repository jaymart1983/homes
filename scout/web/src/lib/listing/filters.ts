// Listing filters of the map (work package UI-01). The server model is ListingFilters in
// scout/scout/core/saved_search.py. Keep the rules of the two in step:
// - Out-of-band rows (in_band false), builder plans and "not for us" rows show only when the filter includes them.
// - A bound on price, beds, baths or size excludes a listing with no value for that field.
// - "Listed within N days" excludes a listing with no list date.
// - An area filter keeps a listing whose point is inside one of the areas (ids from the server).
import type { Feature, FeatureCollection } from '../map/layers/listings';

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

export interface ListingFilters {
	price_min: number | null;
	price_max: number | null;
	beds_min: number | null;
	baths_min: number | null;
	sqft_min: number | null;
	sqft_max: number | null;
	statuses: Status[];
	listed_within_days: number | null;
	area_ids: number[];
	include_builder_plans: boolean;
	include_out_of_band: boolean;
	include_dismissed: boolean;
}

export const DEFAULT_FILTERS: ListingFilters = {
	price_min: null,
	price_max: null,
	beds_min: null,
	baths_min: null,
	sqft_min: null,
	sqft_max: null,
	statuses: [...DEFAULT_STATUSES],
	listed_within_days: null,
	area_ids: [],
	include_builder_plans: false,
	include_out_of_band: false,
	include_dismissed: false
};

const NUMBER_KEYS = ['price_min', 'price_max', 'beds_min', 'baths_min', 'sqft_min', 'sqft_max', 'listed_within_days'] as const;
const BOOL_KEYS = ['include_builder_plans', 'include_out_of_band', 'include_dismissed'] as const;
const STORAGE_KEY = 'scout.listing-filters';

function num(v: unknown): number | null {
	return typeof v === 'number' && Number.isFinite(v) && v >= 0 ? v : null;
}

/** Make a valid filter value from any input (browser storage, a saved search). Bad parts get the default. */
export function normalizeFilters(v: unknown): ListingFilters {
	const src = v && typeof v === 'object' ? (v as Record<string, unknown>) : {};
	const out: ListingFilters = { ...DEFAULT_FILTERS, statuses: [...DEFAULT_STATUSES], area_ids: [] };
	for (const k of NUMBER_KEYS) {
		const v = num(src[k]);
		// The server takes whole numbers for each field except baths.
		out[k] = v === null || k === 'baths_min' ? v : Math.round(v);
	}
	for (const k of BOOL_KEYS) out[k] = src[k] === true;
	if (Array.isArray(src.statuses)) {
		const ok = STATUSES.map((s) => s.id).filter((s) => (src.statuses as unknown[]).includes(s));
		if (ok.length) out.statuses = ok;
	}
	if (Array.isArray(src.area_ids)) {
		out.area_ids = [...new Set(src.area_ids.filter((x): x is number => Number.isInteger(x) && (x as number) > 0))].slice(0, 20);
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
	if (f.area_ids.length) n++;
	const def = new Set(DEFAULT_STATUSES);
	if (f.statuses.length !== def.size || f.statuses.some((s) => !def.has(s))) n++;
	return n;
}

export interface FilterContext {
	/** Ids inside the selected areas. Null when the filter has no area. */
	areaIds: ReadonlySet<number> | null;
	/** Ids that a person marked "not for us". */
	dismissed: ReadonlySet<number>;
	/** Today as YYYY-MM-DD in the local time zone. */
	today: string;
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

/** True when the listing passes each filter part. */
export function passes(f: Feature, flt: ListingFilters, ctx: FilterContext, firstDay: string | null): boolean {
	const p = f.properties ?? {};
	const id = Number(f.id ?? p.id);
	if (!flt.include_out_of_band && p.in_band === false) return false;
	if (!flt.include_builder_plans && p.is_builder_plan === true) return false;
	if (!flt.include_dismissed && ctx.dismissed.has(id)) return false;
	const status = typeof p.status === 'string' ? (p.status as Status) : 'unknown';
	if (!flt.statuses.includes(status)) return false;
	if (!atLeast(p.list_price, flt.price_min) || !atMost(p.list_price, flt.price_max)) return false;
	if (!atLeast(p.beds, flt.beds_min) || !atLeast(p.baths, flt.baths_min)) return false;
	if (!atLeast(p.sqft, flt.sqft_min) || !atMost(p.sqft, flt.sqft_max)) return false;
	if (firstDay !== null && !(typeof p.list_date === 'string' && p.list_date.slice(0, 10) >= firstDay)) return false;
	if (ctx.areaIds !== null && !ctx.areaIds.has(id)) return false;
	return true;
}

/** Return the listings that pass the filters. */
export function applyFilters(fc: FeatureCollection, flt: ListingFilters, ctx: FilterContext): FeatureCollection {
	const firstDay = flt.listed_within_days === null ? null : daysBefore(ctx.today, flt.listed_within_days);
	return { type: 'FeatureCollection', features: fc.features.filter((f) => passes(f, flt, ctx, firstDay)) };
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
