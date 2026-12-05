// The map filter of AiR and AiF (owner, 2026-11-19: "AiR and AiF should be able to filter the map").
// A reply can carry a map entry in its actions: {kind: "map", label, ids, total} (list_listings with
// show_on_map, scout/scout/air/tools.py). The map then shows only those listings and fits to them.
// - The filter is separate from the listing filters of the person. It never goes into a saved search.
// - While it is on, it replaces the listing filters and the Saved Area limit. The ids hold the scope of the AI.
// - Only this page view keeps it. A reload clears it.
import type { FeatureCollection } from '../map/layers/listings';
import type { Msg } from './types';

export interface MapFilterAction {
	kind: 'map';
	label: string;
	ids: number[];
	total: number;
}

export interface AiMapFilter {
	persona: 'AiR' | 'AiF';
	/** The reply that holds the filter. */
	msgId: number;
	label: string;
	ids: number[];
	total: number;
	/** A new value for each apply. The map fits to the listings again. */
	nonce: number;
}

/** Return the map entry of a done AiR or AiF reply, or null. */
export function mapFilterOf(msg: Msg): MapFilterAction | null {
	if (msg.role !== 'air' || msg.state !== 'done' || !Array.isArray(msg.actions)) return null;
	for (const a of msg.actions as unknown[]) {
		const e = a as Partial<MapFilterAction> | null;
		if (!e || e.kind !== 'map' || !Array.isArray(e.ids)) continue;
		const ids = e.ids.filter((id) => Number.isInteger(id) && id > 0);
		const label = typeof e.label === 'string' && e.label.trim() ? e.label.trim() : 'Listings';
		return { kind: 'map', label, ids, total: typeof e.total === 'number' ? e.total : ids.length };
	}
	return null;
}

/** Keep only the listings with these ids. */
export function onlyIds(fc: FeatureCollection, ids: ReadonlySet<number>): FeatureCollection {
	return { ...fc, features: fc.features.filter((f) => ids.has(Number(f.id ?? f.properties?.id))) };
}

/** The box of the point features: [[west, south], [east, north]], or null with no point. */
export function boundsOf(fc: FeatureCollection): [[number, number], [number, number]] | null {
	let w = Infinity;
	let s = Infinity;
	let e = -Infinity;
	let n = -Infinity;
	for (const f of fc.features) {
		if (f.geometry?.type !== 'Point') continue;
		const [x, y] = f.geometry.coordinates as [number, number];
		w = Math.min(w, x);
		s = Math.min(s, y);
		e = Math.max(e, x);
		n = Math.max(n, y);
	}
	return Number.isFinite(w) ? [[w, s], [e, n]] : null;
}

/** The chip text: "AiR: 4+ bd, under $600k · 12". */
export function chipText(f: AiMapFilter): string {
	return `${f.persona}: ${f.label} · ${f.total}`;
}

let current = $state<AiMapFilter | null>(null);

export const aiMapFilter = {
	get current(): AiMapFilter | null {
		return current;
	},
	apply(persona: 'AiR' | 'AiF', msgId: number, a: MapFilterAction): void {
		current = { persona, msgId, label: a.label, ids: a.ids, total: a.total, nonce: Date.now() };
	},
	clear(): void {
		current = null;
	}
};
