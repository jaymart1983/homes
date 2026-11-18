// Owner, 2026-11-18: a selected Saved Area filters the map. The listings outside its shape do not show:
// no pill, no dot, no stack. The page loads all listings at once (/api/listings.geojson) and filters them in
// the browser (lib/listing/filters.ts). So this filter also runs in the browser: one point-in-polygon test
// for each listing when the selection or the data changes. A box test comes first, so most listings cost
// four comparisons. The counts, the Drive mode and the AiR scope then use the same set.
import type { FeatureCollection } from './layers/listings';
import type { AreaGeometry } from './savedAreas';

type Ring = number[][];

/** True when the point is inside the ring (even-odd rule). A point on an edge can go either way. */
export function inRing(x: number, y: number, ring: Ring): boolean {
	let inside = false;
	for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
		const xi = ring[i][0];
		const yi = ring[i][1];
		const xj = ring[j][0];
		const yj = ring[j][1];
		if (yi > y !== yj > y && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside;
	}
	return inside;
}

/** The polygons of a shape: each one is an outer ring and its holes. */
function polygons(g: AreaGeometry): Ring[][] {
	return g.type === 'MultiPolygon' ? g.coordinates : [g.coordinates];
}

/** Return a test for [lon, lat] points: true inside the shape (inside an outer ring, not in a hole). */
export function pointTest(g: AreaGeometry): (lon: number, lat: number) => boolean {
	const parts = polygons(g)
		.filter((rings) => rings.length && rings[0].length >= 4)
		.map((rings) => {
			let w = Infinity;
			let s = Infinity;
			let e = -Infinity;
			let n = -Infinity;
			for (const [x, y] of rings[0]) {
				if (x < w) w = x;
				if (x > e) e = x;
				if (y < s) s = y;
				if (y > n) n = y;
			}
			return { box: [w, s, e, n], rings };
		});
	return (lon, lat) =>
		parts.some(({ box, rings }) => lon >= box[0] && lon <= box[2] && lat >= box[1] && lat <= box[3] && inRing(lon, lat, rings[0]) && !rings.slice(1).some((h) => inRing(lon, lat, h)));
}

/** The point features inside the shape. No shape gives the same collection. */
export function filterToArea(fc: FeatureCollection, g: AreaGeometry | null | undefined): FeatureCollection {
	if (!g) return fc;
	const inside = pointTest(g);
	return {
		...fc,
		features: fc.features.filter((f) => {
			if (f.geometry?.type !== 'Point') return false;
			const [lon, lat] = f.geometry.coordinates as number[];
			return inside(lon, lat);
		})
	};
}
