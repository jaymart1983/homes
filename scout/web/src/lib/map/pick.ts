// The listing under the pointer (owner, 2026-11-18). The hover card and the click use the same pick.
// - The pick takes the marker that MapLibre draws on top: the selected pill, then the price pills
//   (a higher rank draws on top), then the stacks, then the dots.
// - A hit at the pointer point wins. Only when the point has no hit does the pick look in a small box around it.
import type { Map as MapLibreMap, MapGeoJSONFeature, PointLike } from 'maplibre-gl';
import { SELECTED_PREFIX } from './layers/listings';

/** The listing layers, top layer first: the draw order of MapLibre, from the top down. */
export const PICK_LAYERS = ['listings-selected', 'listings-price', 'listings-stacks', 'listings-dots'] as const;

/** The pick boxes of the hover card, in px around the pointer. 0 is the pointer point. */
export const HOVER_SLOP = [0, 3] as const;
/** The pick boxes of a click. The last box gives a tap target of about 20 px. */
export const CLICK_SLOP = [0, 3, 10] as const;

/** The fields of a hit that the order uses. A MapLibre feature has them. */
export interface PickHit {
	layer: { id: string };
	properties: Record<string, unknown>;
}

function rank(h: PickHit): number {
	const r = h.properties.rank;
	return typeof r === 'number' && Number.isFinite(r) ? r : 0;
}

/**
 * Return the hit that draws on top, or null.
 * The layer order comes first. In one layer a higher rank (the symbol-sort-key) draws on top.
 * Hits with the same rank keep the order of MapLibre.
 */
export function topHit<T extends PickHit>(hits: readonly T[], layers: readonly string[] = PICK_LAYERS): T | null {
	let best: T | null = null;
	let bestLayer = Infinity;
	for (const h of hits) {
		const li = layers.indexOf(h.layer.id);
		if (li < 0) continue;
		if (li < bestLayer || (li === bestLayer && best && rank(h) > rank(best))) {
			best = h;
			bestLayer = li;
		}
	}
	return best;
}

/** The listing marker on top under the point. Each slop is a box size in px; the first box with a hit wins. */
export function pickListing(m: MapLibreMap, x: number, y: number, slop: readonly number[]): MapGeoJSONFeature | null {
	const layers = PICK_LAYERS.filter((id) => m.getLayer(id));
	if (!layers.length) return null;
	for (const r of slop) {
		const geom: PointLike | [PointLike, PointLike] =
			r === 0
				? [x, y]
				: [
						[x - r, y - r],
						[x + r, y + r]
					];
		const hit = topHit(m.queryRenderedFeatures(geom, { layers }), layers);
		if (hit) return hit;
	}
	return null;
}

/** A screen box in map px. */
export interface Box {
	x0: number;
	y0: number;
	x1: number;
	y1: number;
}

/** The radius of the box of a dot or a stack, in px. */
const DOT_BOX = 10;

/** The screen box of a listing marker. A pill sits above its point (icon-anchor bottom). */
export function markerBox(m: MapLibreMap, hit: MapGeoJSONFeature): Box | null {
	const g = hit.geometry;
	if (g.type !== 'Point') return null;
	const p = m.project(g.coordinates as [number, number]);
	const selected = hit.layer.id === 'listings-selected';
	const id = selected ? `${SELECTED_PREFIX}${String(hit.properties.price_label ?? '')}` : hit.properties.pill;
	const pill = selected || hit.layer.id === 'listings-price';
	const img = pill && typeof id === 'string' && id && m.hasImage(id) ? m.getImage(id) : null;
	if (!img) return { x0: p.x - DOT_BOX, y0: p.y - DOT_BOX, x1: p.x + DOT_BOX, y1: p.y + DOT_BOX };
	// The selected pill has icon-size 1.4 (layers/listings.ts).
	const size = selected ? 1.4 : 1;
	const w = (img.data.width / img.pixelRatio) * size;
	const h = (img.data.height / img.pixelRatio) * size;
	return { x0: p.x - w / 2, y0: p.y - h, x1: p.x + w / 2, y1: p.y };
}

/** True when the point is in the box. */
export function inBox(b: Box, x: number, y: number): boolean {
	return x >= b.x0 && x <= b.x1 && y >= b.y0 && y <= b.y1;
}
