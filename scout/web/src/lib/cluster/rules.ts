// Amenity cluster rules in the browser (work package AI-11b, subsystem-area-intel.md section 7.6).
// The server model is ParamsIn and RuleIn in scout/scout/core/cluster_view.py. Keep the two in step.
// This file has no network call and no page state, so that a test can run each function alone.

export type ResMode = 'off' | 'count' | 'density';
export type Intent = 'live_near' | 'avoid';

export interface ClusterParams {
	categories: string[];
	min_count: number;
	/** Cluster distance in meters. Null: 1 block of each rule area. */
	eps_m: number | null;
	res_mode: ResMode;
	/** Distance of the homes test in meters. Null: the cluster distance. */
	res_dist_m: number | null;
	min_res_units: number;
	min_units_acre: number;
	include_unknown: boolean;
	exclude_chains: boolean;
	region: 'utah' | 'boise' | null;
}

export interface CategoryGroup {
	key: string;
	label: string;
	categories: string[];
}

/** "Your rule" (design section 7.6). The server sends the same values with the controls. */
export const YOUR_RULE: ClusterParams = {
	categories: ['restaurant', 'fast_food', 'coffee', 'wine_bar', 'winery', 'brewery'],
	min_count: 3,
	eps_m: null,
	res_mode: 'count',
	res_dist_m: null,
	min_res_units: 1,
	min_units_acre: 3,
	include_unknown: false,
	exclude_chains: false,
	region: null
};

export const INTENT_COLOR: Record<Intent, string> = { live_near: '#2E7D32', avoid: '#B91C1C' };
export const INTENT_LABEL: Record<Intent, string> = { live_near: 'Live near', avoid: 'Avoid' };
export const EPS_MIN = 50;
export const EPS_MAX = 400;
/** Wait this long after the last change of a control before the query goes out (design section 7.6). */
export const QUERY_DELAY_MS = 300;

export function sameParams(a: ClusterParams, b: ClusterParams): boolean {
	return JSON.stringify({ ...a, categories: [...a.categories].sort() }) === JSON.stringify({ ...b, categories: [...b.categories].sort() });
}

/** True when each category of the group is in the rule. */
export function groupOn(p: ClusterParams, g: CategoryGroup): boolean {
	return g.categories.every((c) => p.categories.includes(c));
}

/** Turn one check box on or off. The last group stays on, because a rule needs one category or more. */
export function toggleGroup(p: ClusterParams, g: CategoryGroup): ClusterParams {
	const on = groupOn(p, g);
	const rest = p.categories.filter((c) => !g.categories.includes(c));
	if (on && rest.length === 0) return p;
	return { ...p, categories: on ? rest : [...rest, ...g.categories] };
}

function clamp(v: number, lo: number, hi: number): number {
	return Math.min(hi, Math.max(lo, v));
}

/** Make valid rule values from any input (browser storage). A bad part gets the value of "Your rule". */
export function normalizeParams(v: unknown): ClusterParams {
	const s = v && typeof v === 'object' ? (v as Record<string, unknown>) : {};
	const num = (x: unknown): number | null => (typeof x === 'number' && Number.isFinite(x) ? x : null);
	const cats = Array.isArray(s.categories) ? YOUR_RULE.categories.filter((c) => (s.categories as unknown[]).includes(c)) : [];
	const eps = num(s.eps_m);
	const dist = num(s.res_dist_m);
	return {
		categories: cats.length ? cats : [...YOUR_RULE.categories],
		min_count: clamp(Math.round(num(s.min_count) ?? YOUR_RULE.min_count), 2, 10),
		eps_m: eps === null ? null : clamp(Math.round(eps), EPS_MIN, EPS_MAX),
		res_mode: s.res_mode === 'off' || s.res_mode === 'density' ? s.res_mode : 'count',
		res_dist_m: dist === null || dist <= 0 ? null : clamp(Math.round(dist), 1, 1000),
		min_res_units: clamp(num(s.min_res_units) ?? 1, 0, 100000),
		min_units_acre: clamp(num(s.min_units_acre) ?? 3, 0, 100),
		include_unknown: s.include_unknown === true,
		exclude_chains: s.exclude_chains === true,
		region: s.region === 'utah' || s.region === 'boise' ? s.region : null
	};
}

/** The distance label of the slider. */
export function distanceLabel(p: ClusterParams): string {
	return p.eps_m === null ? '1 block' : `${p.eps_m} m`;
}

export interface ListingLine {
	rule_id: number;
	rule_name: string;
	intent: Intent;
	color: string;
	cluster_id: string;
	n_places: number;
	inside: boolean;
	distance_m: number;
}

/** "Inside cluster X" or "320 m from cluster X" (design section 7.6). */
export function lineText(l: ListingLine): string {
	return l.inside ? `Inside cluster ${l.rule_name}` : `${l.distance_m} m from cluster ${l.rule_name}`;
}

export interface Debouncer<T> {
	/** Give a new value. The call starts the wait again. */
	push(value: T): void;
	/** Drop the waiting value. */
	cancel(): void;
}

/**
 * Call fn one time with the last value, delayMs after the last push.
 * Thus a moving slider sends no query, and a slider that stops sends one query.
 */
export function debouncer<T>(fn: (value: T) => void, delayMs: number = QUERY_DELAY_MS): Debouncer<T> {
	let timer: ReturnType<typeof setTimeout> | null = null;
	return {
		push(value: T) {
			if (timer !== null) clearTimeout(timer);
			timer = setTimeout(() => {
				timer = null;
				fn(value);
			}, delayMs);
		},
		cancel() {
			if (timer !== null) clearTimeout(timer);
			timer = null;
		}
	};
}

/** Short source label of a status reason code (scout/scout/core/place_status.py). */
export function reasonLabel(reason: string): string {
	if (reason === 'person') return 'marked by a person';
	if (reason.startsWith('osm_')) return 'OpenStreetMap';
	if (reason.startsWith('foursquare_')) return 'Foursquare';
	if (reason.startsWith('overture_')) return 'Overture';
	return 'no source';
}
