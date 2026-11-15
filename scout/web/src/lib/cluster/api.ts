// Amenity cluster API of the web app (work package AI-11b). The server is scout/scout/api/clusters.py.
// Each request goes to the app origin. The cluster query runs in the database and sends no outbound request.
import { api } from '../api';
import type { FeatureCollection } from '../map/layers';
import type { ClusterParams, CategoryGroup, Intent, ListingLine } from './rules';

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
