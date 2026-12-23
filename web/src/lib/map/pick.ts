// The map feature under the pointer (owner, 2026-11-18). The hover card and the click use the same pick.
// - The pick takes the feature that MapLibre draws on top: the layer that is higher in the style wins.
//   In one symbol layer a higher rank (the symbol-sort-key) draws on top, for example the price pills.
// - A hit at the pointer point wins. Only when the point has no hit does the pick look in a small box around it.
import type { Map as MapLibreMap, MapGeoJSONFeature, PointLike } from 'maplibre-gl';
import { PINNED, PINNED_PREFIX, SELECTED_PREFIX } from './layers/listings';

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
 * Return the hit that draws on top, or null. order: the layer ids of the style, bottom layer first.
 * A layer that is later in the order wins. In one layer a higher rank (the symbol-sort-key) wins.
 * Hits with the same rank keep the order of MapLibre (the top feature first).
 */
export function topHit<T extends PickHit>(hits: readonly T[], order: readonly string[]): T | null {
	let best: T | null = null;
	let bestZ = -1;
	for (const h of hits) {
		const z = order.indexOf(h.layer.id);
		if (z < 0) continue;
		if (z > bestZ || (z === bestZ && best && rank(h) > rank(best))) {
			best = h;
			bestZ = z;
		}
	}
	return best;
}

/** The query box of one slop step. */
export function around(x: number, y: number, r: number): PointLike | [PointLike, PointLike] {
	return r === 0
		? [x, y]
		: [
				[x - r, y - r],
				[x + r, y + r]
			];
}

/**
 * The feature on top under the point, from the given layers. Each slop is a box size in px.
 * The first box with a hit wins.
 */
export function pickAt(m: MapLibreMap, x: number, y: number, slop: readonly number[], layers: readonly string[]): MapGeoJSONFeature | null {
	const ids = layers.filter((id) => m.getLayer(id));
	if (!ids.length) return null;
	const order = m.getLayersOrder();
	for (const r of slop) {
		const hit = topHit(m.queryRenderedFeatures(around(x, y, r), { layers: ids }), order);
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

/** The radius of the box of a dot, a stack or a pin, in px. */
const DOT_BOX = 10;
/** The radius of the box of a line or a polygon: a small box around the pointer, in px. */
const AREA_BOX = 4;

/** The screen box of a hovered feature. A pill sits above its point (icon-anchor bottom). x, y: the pointer. */
export function hitBox(m: MapLibreMap, hit: MapGeoJSONFeature, x: number, y: number): Box {
	const g = hit.geometry;
	if (g.type !== 'Point') return { x0: x - AREA_BOX, y0: y - AREA_BOX, x1: x + AREA_BOX, y1: y + AREA_BOX };
	const p = m.project(g.coordinates as [number, number]);
	const pinned = hit.layer.id === PINNED;
	const selected = hit.layer.id === 'listings-selected' || (pinned && hit.properties.pin_selected === true);
	const label = String(hit.properties.price_label ?? '');
	const id = pinned ? `${PINNED_PREFIX}${label}` : selected ? `${SELECTED_PREFIX}${label}` : hit.properties.pill;
	const pill = pinned || selected || hit.layer.id === 'listings-price';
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
