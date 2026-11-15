// Distance and nearest-listing functions for the drive modes.
// The functions run in the browser on the loaded GeoJSON. They send no request.
import type { DriveMark, DrivePosition, ListingFeature, NearbyListing } from './types';

/** Mean earth radius in meters (IUGG). */
export const EARTH_RADIUS_M = 6_371_008.8;

const RAD = Math.PI / 180;

/** Great-circle distance in meters between two points (haversine formula). */
export function distanceMeters(aLat: number, aLon: number, bLat: number, bLon: number): number {
	const dLat = (bLat - aLat) * RAD;
	const dLon = (bLon - aLon) * RAD;
	const h = Math.sin(dLat / 2) ** 2 + Math.cos(aLat * RAD) * Math.cos(bLat * RAD) * Math.sin(dLon / 2) ** 2;
	return 2 * EARTH_RADIUS_M * Math.asin(Math.min(1, Math.sqrt(h)));
}

/** Return [lon, lat] of a GeoJSON Point feature. Return null for each other geometry or a bad value. */
export function featurePoint(f: ListingFeature): [number, number] | null {
	const g = f.geometry;
	if (!g || g.type !== 'Point' || !Array.isArray(g.coordinates)) return null;
	const [lon, lat] = g.coordinates as unknown[];
	if (typeof lon !== 'number' || typeof lat !== 'number') return null;
	if (!Number.isFinite(lon) || !Number.isFinite(lat)) return null;
	if (lat < -90 || lat > 90 || lon < -180 || lon > 180) return null;
	return [lon, lat];
}

/** Return the listing ID of a feature, or null when the feature has no integer ID. */
export function featureId(f: ListingFeature): number | null {
	const raw = f.id ?? f.properties?.id;
	const n = typeof raw === 'string' && raw.trim() !== '' ? Number(raw) : raw;
	return typeof n === 'number' && Number.isSafeInteger(n) && n > 0 ? n : null;
}

function num(v: unknown): number | null {
	return typeof v === 'number' && Number.isFinite(v) ? v : null;
}

function text(v: unknown): string | null {
	return typeof v === 'string' && v.trim() !== '' ? v.trim() : null;
}

export interface NearestOptions {
	/** Maximum number of results. */
	limit: number;
	/** Ignore each listing that is farther than this distance. */
	maxDistanceM: number;
	/** Return true for a listing that the drive mode can show. */
	eligible: (props: Record<string, unknown>) => boolean;
	/** Return the mark of a listing. */
	markOf: (props: Record<string, unknown>, nowMs: number) => DriveMark;
	/** Time for the mark rule in milliseconds since 1970-01-01 UTC. */
	nowMs: number;
}

/**
 * Return the nearest eligible listings, nearest first. Equal distances sort by listing ID.
 * A linear scan is sufficient for some thousand listings at one position each few seconds.
 */
export function nearestListings(
	features: readonly ListingFeature[],
	pos: Pick<DrivePosition, 'lat' | 'lon'>,
	opts: NearestOptions
): NearbyListing[] {
	if (opts.limit <= 0) return [];
	const out: NearbyListing[] = [];
	for (const f of features) {
		const props = f.properties ?? {};
		if (!opts.eligible(props)) continue;
		const pt = featurePoint(f);
		const id = featureId(f);
		if (!pt || id === null) continue;
		const d = distanceMeters(pos.lat, pos.lon, pt[1], pt[0]);
		if (d > opts.maxDistanceM) continue;
		out.push({
			id,
			lat: pt[1],
			lon: pt[0],
			distanceM: d,
			price: props.price_known === false ? null : num(props.list_price),
			beds: num(props.beds),
			baths: num(props.baths),
			sqft: num(props.sqft),
			address: text(props.address_line),
			city: text(props.city),
			mark: opts.markOf(props, opts.nowMs)
		});
	}
	out.sort((a, b) => a.distanceM - b.distanceM || a.id - b.id);
	return out.slice(0, opts.limit);
}
