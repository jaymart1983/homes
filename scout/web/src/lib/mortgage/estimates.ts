// One shared cache of the listing mortgage estimates (owner, 2026-11-18). The pane header, the Mortgage section and
// the map hover card each need GET /api/mortgage/listings/{id}. Each listing loads once in CACHE_MS.
import { api } from '../api';
import type { ListingEstimate } from './types';

export const CACHE_MS = 5 * 60 * 1000;
const cache = new Map<number, { at: number; value: Promise<ListingEstimate> }>();

/** The estimate of a listing with the household defaults. A failed load is not cached. */
export function getEstimate(id: number): Promise<ListingEstimate> {
	const hit = cache.get(id);
	if (hit && Date.now() - hit.at < CACHE_MS) return hit.value;
	const value = api<ListingEstimate>(`/api/mortgage/listings/${id}`);
	cache.set(id, { at: Date.now(), value });
	value.catch(() => cache.delete(id));
	return value;
}

/** Forget each estimate, for example after a save of the profile. */
export function clearEstimates(): void {
	cache.clear();
}
