// Amenity cluster API of the web app (work package AI-11b). The server is scout/scout/api/clusters.py.
// Each request goes to the app origin. The cluster query runs in the database and sends no outbound request.
import { api } from '../api';
import type { FeatureCollection } from '../map/layers';
import { INTENT_COLOR, type ClusterParams, type CategoryGroup, type Intent, type ListingLine } from './rules';

export interface Preset {
	key: string;
	name: string;
	params: ClusterParams;
}

export interface SavedRule {
	id: number;
	name: string;
	intent: Intent;
	color: string;
	preset: boolean;
	params: ClusterParams;
	stored: { computed_at: string; n_clusters: number; n_places: number; stale: boolean } | null;
}

export interface RuleArea {
	id: number;
	name: string;
	region: string;
	block_m: number | null;
}

export interface Controls {
	presets: Preset[];
	rules: SavedRule[];
	groups: CategoryGroup[];
	areas: RuleArea[];
	limits: { max_rules: number };
}

export interface ClusterProps {
	id: string;
	area: string;
	eps_m: number | null;
	n_places: number;
	counts: Record<string, number>;
	homes: number;
	acres: number;
	units_per_acre: number | null;
	length_m: number;
	lat: number;
	lon: number;
	place_ids: number[];
}

export interface ClusterPlace {
	id: number;
	name: string;
	category: string;
	chain: boolean;
	status: 'open' | 'closed' | 'unknown';
	reason: string;
	reason_text: string;
}

export interface RuleBody extends ClusterParams {
	name: string;
	intent: Intent;
	color: string;
}

export interface ListingDistances {
	live_near: Record<string, number>;
	avoid: Record<string, number>;
	max_m: number;
}

export interface StoredChoice {
	params: ClusterParams;
	intent: Intent;
	color: string;
}

/** A preset uses the values of its seeded rule, because test T-C1 can change them. Null: no such preset. */
export function storedPreset(controls: Controls | null, key: string): StoredChoice | null {
	const preset = controls?.presets.find((x) => x.key === key);
	if (!preset) return null;
	const seeded = controls?.rules.find((r) => r.preset && r.name === preset.name);
	return seeded ? { params: seeded.params, intent: seeded.intent, color: seeded.color } : { params: preset.params, intent: 'live_near', color: INTENT_COLOR.live_near };
}

/**
 * The server values of a stored choice "preset:<key>" or "rule:<id>".
 * Null: the rule or the preset does not exist. Undefined: the choice is "custom" and has no server values.
 */
export function serverChoice(controls: Controls, active: string): StoredChoice | null | undefined {
	if (active.startsWith('preset:')) return storedPreset(controls, active.slice(7));
	if (!active.startsWith('rule:')) return undefined;
	const r = controls.rules.find((x) => `rule:${x.id}` === active);
	return r ? { params: r.params, intent: r.intent, color: r.color } : null;
}

export function loadControls(signal?: AbortSignal): Promise<Controls> {
	return api<Controls>('/api/clusters/controls', { signal });
}

export function queryClusters(params: ClusterParams, signal?: AbortSignal): Promise<FeatureCollection> {
	return api<FeatureCollection>('/api/clusters/query', { method: 'POST', body: params, signal });
}

export async function loadClusterPlaces(ids: number[], signal?: AbortSignal): Promise<ClusterPlace[]> {
	if (!ids.length) return [];
	const r = await api<{ places: ClusterPlace[] }>('/api/clusters/places', { method: 'POST', body: { place_ids: ids.slice(0, 500) }, signal });
	return r.places;
}

export function createRule(body: RuleBody): Promise<SavedRule> {
	return api<SavedRule>('/api/clusters/rules', { method: 'POST', body });
}

export function updateRule(id: number, body: RuleBody): Promise<SavedRule> {
	return api<SavedRule>(`/api/clusters/rules/${id}`, { method: 'PUT', body });
}

export function deleteRule(id: number): Promise<null> {
	return api<null>(`/api/clusters/rules/${id}`, { method: 'DELETE' });
}

export async function loadListingLines(listingId: number, signal?: AbortSignal): Promise<ListingLine[]> {
	const r = await api<{ clusters: ListingLine[] }>(`/api/listings/${listingId}/clusters`, { signal });
	return r.clusters;
}

export function loadListingDistances(signal?: AbortSignal): Promise<ListingDistances> {
	return api<ListingDistances>('/api/clusters/listing-distances', { signal });
}

const PREF_KEY = 'scout.clusters';

export interface ClusterPrefs {
	on: boolean;
	/** "preset:<key>", "rule:<id>" or "custom". */
	active: string;
	params: unknown;
	intent: Intent;
	color: string | null;
}

export function readClusterPrefs(): ClusterPrefs {
	const base: ClusterPrefs = { on: false, active: 'preset:your_rule', params: null, intent: 'live_near', color: null };
	try {
		const v = JSON.parse(localStorage.getItem(PREF_KEY) ?? '{}') as Record<string, unknown>;
		return {
			on: v.on === true,
			active: typeof v.active === 'string' ? v.active : base.active,
			params: v.params ?? null,
			intent: v.intent === 'avoid' ? 'avoid' : 'live_near',
			color: typeof v.color === 'string' && /^#[0-9A-Fa-f]{6}$/.test(v.color) ? v.color : null
		};
	} catch {
		return base;
	}
}

export function writeClusterPrefs(p: ClusterPrefs): void {
	try {
		localStorage.setItem(PREF_KEY, JSON.stringify(p));
	} catch {
		// The choice then applies to this page view only.
	}
}
