// Saved Areas of the map (AIR-PLAN section 3.3 and section 4, "S5 Map").
// The dropdown lists the areas. A click fits the map to the area and selects it.
// The selection is in localStorage key "scout.savedArea". Storage can fail. Each read and write is in try/catch.
import { api, ApiError } from '../api';
import type { FeatureCollection } from './layers/listings';
import type { CameraRequest } from './types';

export const SELECTED_KEY = 'scout.savedArea';
export const NAME_MAX = 60;

export type Bounds = [number, number, number, number];

export interface PolygonGeometry {
	type: 'Polygon';
	coordinates: number[][][];
}

/** Owner, 2026-11-18: AiR and AiF can save a boundary with several parts and holes. */
export interface MultiPolygonGeometry {
	type: 'MultiPolygon';
	coordinates: number[][][][];
}

export type AreaGeometry = PolygonGeometry | MultiPolygonGeometry;

export interface SavedArea {
	id: number;
	name: string;
	/** West, south, east, north. */
	bounds: Bounds;
	geometry: AreaGeometry;
	/** air or aif: AiR or AiF saved the area from research. */
	source: 'bounds' | 'drawn' | 'seed' | 'air' | 'aif';
	/** How AiR or AiF found the boundary. Null for an area of a person. */
	note?: string | null;
	listing_count: number;
	created_by: number | null;
	owner_name?: string | null;
	access?: 'owner' | 'edit' | 'view';
	mine?: boolean;
	/** Owner, 2026-11-18: what the area added to the data pulls. Old servers send none. */
	coverage?: AreaCoverage;
}

/** The data pull state of an area (scout.core.area_coverage). */
export interface AreaCoverage {
	/** covered: other areas cover it. added: it added a pull. too_large, over_budget, off: no pull added. */
	state: 'covered' | 'added' | 'too_large' | 'over_budget' | 'off';
	searches_per_day: number;
	note: string | null;
	/** ready: the data is up to date. loading: the first pull has not finished. none: no pull. */
	data?: 'ready' | 'loading' | 'none';
	/** False when no parcel source covers the area (outside Salt Lake, Utah and Ada counties). */
	parcels?: boolean;
}

/** What a new area of this shape adds to the data pulls. It saves nothing. */
export function previewCoverage(shape: { bounds: Bounds } | { geometry: PolygonGeometry }, signal?: AbortSignal): Promise<AreaCoverage> {
	return api<AreaCoverage>('/api/saved-areas/coverage', { method: 'POST', body: shape, signal });
}

/** The short text of a coverage preview for the save form. */
export function coverageText(c: AreaCoverage): string {
	if (c.state === 'added') return `Adds about ${c.searches_per_day} ${c.searches_per_day === 1 ? 'search' : 'searches'} a day`;
	if (c.state === 'covered') return 'Data already pulled here';
	return c.note ?? 'No data pull added';
}

/** The status text of an area row: the first pull, then up to date. */
export function coverageStatus(a: Pick<SavedArea, 'coverage'>): string | null {
	const d = a.coverage?.data;
	if (d === 'loading') return 'Loading data…';
	if (d === 'ready') return 'Up to date';
	if (d === 'none') return 'No data pull';
	return null;
}

/** Return the list of areas. A server with no Saved Areas API (404) gives an empty list. */
export async function loadAreas(signal?: AbortSignal): Promise<SavedArea[]> {
	try {
		const r = await api<{ areas: SavedArea[] }>('/api/saved-areas', { signal });
		return Array.isArray(r.areas) ? r.areas : [];
	} catch (err) {
		if (err instanceof ApiError && err.status === 404) return [];
		throw err;
	}
}

export function createArea(name: string, shape: { bounds: Bounds } | { geometry: PolygonGeometry }): Promise<SavedArea> {
	return api<SavedArea>('/api/saved-areas', { method: 'POST', body: { name, ...shape } });
}

export function renameArea(id: number, name: string): Promise<SavedArea> {
	return api<SavedArea>(`/api/saved-areas/${id}`, { method: 'PATCH', body: { name } });
}

export async function deleteArea(id: number): Promise<void> {
	await api<unknown>(`/api/saved-areas/${id}`, { method: 'DELETE' });
}

/** Return the tooltip of an area row: the listing count, and for an AI area its author and boundary note. */
export function areaTitle(a: SavedArea, count: string): string {
	if (a.source !== 'air' && a.source !== 'aif') return `${count} listings`;
	const who = a.source === 'air' ? 'AiR' : 'AiF';
	return `${count} listings · Saved by ${who}${a.note ? ` · ${a.note}` : ''}`;
}

/** Return true when two area lists show the same rows. The map poll then keeps the old list. */
export function sameAreas(a: SavedArea[], b: SavedArea[]): boolean {
	if (a.length !== b.length) return false;
	return a.every((x, i) => {
		const y = b[i];
		return (
			x.id === y.id &&
			x.name === y.name &&
			x.listing_count === y.listing_count &&
			x.bounds.join() === y.bounds.join() &&
			x.coverage?.data === y.coverage?.data
		);
	});
}

/** Return the clean name, or null when the name is empty or too long. */
export function cleanName(name: string): string | null {
	const text = name.split(/\s+/).filter(Boolean).join(' ');
	return text.length >= 1 && text.length <= NAME_MAX ? text : null;
}

/** Return true when another area has the same name (case-insensitive). */
export function nameTaken(areas: SavedArea[], name: string, exceptId: number | null = null): boolean {
	const low = name.toLowerCase();
	return areas.some((a) => a.id !== exceptId && a.name.toLowerCase() === low);
}

export function readSelected(store: Pick<Storage, 'getItem'> | null = safeLocal()): number | null {
	try {
		const v = Number(store?.getItem(SELECTED_KEY) ?? '');
		return Number.isInteger(v) && v > 0 ? v : null;
	} catch {
		return null;
	}
}

export function writeSelected(id: number | null, store: Pick<Storage, 'setItem' | 'removeItem'> | null = safeLocal()): void {
	try {
		if (id === null) store?.removeItem(SELECTED_KEY);
		else store?.setItem(SELECTED_KEY, String(id));
	} catch {
		// The selection applies to this page view only.
	}
}

function safeLocal(): Storage | null {
	try {
		return typeof localStorage === 'undefined' ? null : localStorage;
	} catch {
		return null;
	}
}

/** The camera request that fits the map to the area. */
export function cameraFor(area: Pick<SavedArea, 'bounds'>, nonce = Date.now()): CameraRequest {
	const [w, s, e, n] = area.bounds;
	return {
		bounds: [
			[w, s],
			[e, n]
		],
		nonce
	};
}

/** The outline of the selected area for the map. No area gives an empty collection. */
export function outline(area: SavedArea | null): FeatureCollection {
	if (!area) return { type: 'FeatureCollection', features: [] };
	return {
		type: 'FeatureCollection',
		features: [{ type: 'Feature', id: area.id, geometry: area.geometry, properties: { id: area.id, name: area.name, listing_count: area.listing_count } }]
	};
}

/** Round the map bounds to 6 decimals and keep them inside the world. */
export function cleanBounds(b: Bounds): Bounds {
	const r = (v: number) => Math.round(v * 1e6) / 1e6;
	const w = Math.max(-180, r(b[0]));
	const s = Math.max(-90, r(b[1]));
	const e = Math.min(180, r(b[2]));
	const n = Math.min(90, r(b[3]));
	return [w, s, e, n];
}
