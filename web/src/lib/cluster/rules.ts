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
	/** Required groups (CLU-02). A cluster needs one place of each group. Empty: no requirement. */
	require_groups: string[][];
}

/** Each category key that the server accepts (ALLOWED_CATEGORIES in cluster_view.py). */
export const ALL_CATEGORIES = ['restaurant', 'fast_food', 'coffee', 'wine_bar', 'winery', 'brewery', 'bar'];
/** Maximum count of required groups (MAX_REQUIRE_GROUPS in clusters.py). */
export const MAX_REQUIRE_GROUPS = 5;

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
	region: null,
	require_groups: []
};

export const INTENT_COLOR: Record<Intent, string> = { live_near: '#2E7D32', avoid: '#B91C1C' };
export const INTENT_LABEL: Record<Intent, string> = { live_near: 'Live near', avoid: 'Avoid' };
export const EPS_MIN = 50;
export const EPS_MAX = 400;
/** Wait this long after the last change of a control before the query goes out (design section 7.6). */
export const QUERY_DELAY_MS = 300;

/** The params as JSON with sorted keys and sorted category lists. The key order of the source does not matter. */
function canonical(p: ClusterParams): string {
	const v: Record<string, unknown> = {
		...p,
		categories: [...p.categories].sort(),
		require_groups: (p.require_groups ?? []).map((g) => [...g].sort())
	};
	return JSON.stringify(Object.keys(v).sort().map((k) => [k, v[k]]));
}

export function sameParams(a: ClusterParams, b: ClusterParams): boolean {
	return canonical(a) === canonical(b);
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
	const categories = on ? rest : [...rest, ...g.categories];
	return { ...p, categories, require_groups: pruneGroups(p.require_groups ?? [], categories) };
}

/** Keep only the keys of the categories in each required group. Remove each empty group. */
export function pruneGroups(groups: string[][], categories: string[]): string[][] {
	return groups.map((grp) => grp.filter((c) => categories.includes(c))).filter((grp) => grp.length > 0);
}

/** True when the required group has a category of the check box group. */
export function reqOn(grp: string[], g: CategoryGroup): boolean {
	return g.categories.some((c) => grp.includes(c));
}

/** The check box groups that the rule has. Only these can go in a required group. */
export function ruleGroups(p: ClusterParams, groups: CategoryGroup[]): CategoryGroup[] {
	return groups.filter((g) => g.categories.some((c) => p.categories.includes(c)));
}

/** Turn one category of a required group on or off. The last category of a group stays on. */
export function toggleReq(p: ClusterParams, index: number, g: CategoryGroup): ClusterParams {
	const groups = p.require_groups ?? [];
	const grp = groups[index];
	if (!grp) return p;
	const next = reqOn(grp, g) ? grp.filter((c) => !g.categories.includes(c)) : [...grp, ...g.categories.filter((c) => p.categories.includes(c) && !grp.includes(c))];
	if (next.length === 0) return p;
	return { ...p, require_groups: groups.map((x, i) => (i === index ? next : x)) };
}

/** Add a required group with the first category group of the rule. */
export function addReq(p: ClusterParams, groups: CategoryGroup[]): ClusterParams {
	const current = p.require_groups ?? [];
	const first = ruleGroups(p, groups)[0];
	if (!first || current.length >= MAX_REQUIRE_GROUPS) return p;
	return { ...p, require_groups: [...current, first.categories.filter((c) => p.categories.includes(c))] };
}

export function removeReq(p: ClusterParams, index: number): ClusterParams {
	return { ...p, require_groups: (p.require_groups ?? []).filter((_, i) => i !== index) };
}

function clamp(v: number, lo: number, hi: number): number {
	return Math.min(hi, Math.max(lo, v));
}

/** Make valid rule values from any input (browser storage). A bad part gets the value of "Your rule". */
export function normalizeParams(v: unknown): ClusterParams {
	const s = v && typeof v === 'object' ? (v as Record<string, unknown>) : {};
	const num = (x: unknown): number | null => (typeof x === 'number' && Number.isFinite(x) ? x : null);
	const picked = Array.isArray(s.categories) ? ALL_CATEGORIES.filter((c) => (s.categories as unknown[]).includes(c)) : [];
	const cats = picked.length ? picked : [...YOUR_RULE.categories];
	const groups = Array.isArray(s.require_groups)
		? (s.require_groups as unknown[]).filter((g): g is unknown[] => Array.isArray(g)).map((g) => cats.filter((c) => g.includes(c)))
		: [];
	const eps = num(s.eps_m);
	const dist = num(s.res_dist_m);
	return {
		categories: cats,
		require_groups: groups.filter((g) => g.length > 0).slice(0, MAX_REQUIRE_GROUPS),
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
