// Build the map scope of AiR from the map state (AIR-PLAN section 3.2, stream S5).
// Pure functions with no Svelte state, so that the unit tests can run them.
import type { FeatureCollection } from '../map/layers/listings';
import type { Selection } from '../map/types';
import type { MapScope } from './scope.svelte';

/** Same value as MAX_VISIBLE_IDS in scope.svelte.ts. That file uses runes, so the unit tests cannot import it. */
export const VISIBLE_CAP = 500;

/** Return the ids of the listings inside the bounds (west, south, east, north), at most cap, and the full count. */
export function idsInBounds(fc: FeatureCollection, bounds: [number, number, number, number] | null, cap = VISIBLE_CAP): { ids: number[]; total: number } {
	if (!bounds) return { ids: [], total: 0 };
	const [w, s, e, n] = bounds;
	const ids: number[] = [];
	let total = 0;
	for (const f of fc.features) {
		if (f.geometry?.type !== 'Point') continue;
		const [lon, lat] = f.geometry.coordinates as number[];
		if (!(lon >= w && lon <= e && lat >= s && lat <= n)) continue;
		total++;
		if (ids.length < cap) ids.push(Number(f.id ?? f.properties?.id));
	}
	return { ids, total };
}

/** The selection of the map as a scope value. A stack has no single record and gives null. */
export function scopeSelection(s: Selection | null): MapScope['selected'] {
	if (!s) return null;
	switch (s.kind) {
		case 'listing':
			return { type: 'listing', id: s.id };
		case 'place':
			return { type: 'place', id: s.id };
		case 'campground': {
			const id = Number(s.properties.id);
			return Number.isFinite(id) ? { type: 'place', id } : null;
		}
		case 'events': {
			const id = Number(s.pins[0]?.id);
			return Number.isFinite(id) ? { type: 'event', id } : null;
		}
		case 'cluster':
			return { type: 'cluster', id: s.id };
		default:
			return null;
	}
}

export interface ScopeInput {
	bounds: [number, number, number, number] | null;
	zoom: number | null;
	savedArea: { id: number; name: string; bounds?: [number, number, number, number] } | null;
	/** The filtered listings (the map data). */
	shown: FeatureCollection;
	listingsOn: boolean;
	layers: string[];
	filters: Record<string, unknown>;
	selection: Selection | null;
}

/** The scope patch for mapScope.set(). The mode is "saved_area" when an area is selected, else "view". */
export function buildScope(i: ScopeInput): Partial<MapScope> {
	const visible = i.listingsOn ? idsInBounds(i.shown, i.bounds) : { ids: [], total: 0 };
	return {
		mode: i.savedArea ? 'saved_area' : 'view',
		bounds: i.bounds ? (i.bounds.map((v) => Math.round(v * 1e6) / 1e6) as [number, number, number, number]) : null,
		zoom: i.zoom === null ? null : Math.round(i.zoom * 100) / 100,
		saved_area_id: i.savedArea?.id ?? null,
		saved_area_name: i.savedArea?.name ?? null,
		saved_area_bounds: i.savedArea?.bounds ? (i.savedArea.bounds.map((v) => Math.round(v * 1e6) / 1e6) as [number, number, number, number]) : null,
		visible_listing_ids: visible.ids,
		visible_listing_total: visible.total,
		layers: [...i.layers],
		filters: { ...i.filters },
		selected: scopeSelection(i.selection)
	};
}
