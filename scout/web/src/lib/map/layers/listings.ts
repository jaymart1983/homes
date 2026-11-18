// Listing layer of the map (AIR-PLAN section 4, "S5 Map", markers). Zillow-style markers (owner, 2026-11-17).
//
// - No clusters. Each listing is a small dot at each zoom. The dot gets smaller when the map zooms out.
// - From PRICE_ZOOM, a price pill ("$725K") shows above the dot, with a small pointer to the dot.
//   Pills do not overlap. A pill that collides with another pill does not show. Its dot stays.
//   Favorites come first in the collision order.
// - Stacks: listings at the same point (condo buildings, legacy rows with one shared point) draw one dot.
//   From PRICE_ZOOM the stack shows a count badge. A tap opens the list of the stack.
// - No layer draws a photo.
// The filter sheet (lib/listing/filters.ts) removes rows before this module sees them.
import type { GeoJSONSource, Map as MapLibreMap } from 'maplibre-gl';

export const LISTINGS = 'listings';

/** Price pills and stack badges show from this zoom. */
export const PRICE_ZOOM = 12.5;
/** Dot radius in pixels at each zoom stop: [zoom, radius]. */
export const DOT_RADIUS_STOPS: [number, number][] = [
	[6, 1.5],
	[9, 3],
	[12, 5],
	[15, 7]
];
/** Two listings closer than this (in degrees, about 1 m) share one stack. */
const STACK_DECIMALS = 5;

export const LISTING_LAYERS = ['listings-dots', 'listings-stacks', 'listings-stack-count', 'listings-price'];
/** Layers that take a tap, top layer first. */
export const LISTING_CLICK_LAYERS = ['listings-price', 'listings-stacks', 'listings-dots'];

/** Text colors of the price pill. A gold pill needs dark text. */
export const PILL_TEXT = '#ffffff';
export const PILL_TEXT_FAVORITE = '#1b1b1b';

/** Image ids of the price pill, one for each marker color. */
export const PILL_IMAGES = { listing: 'listing-pill', legacy: 'listing-pill-legacy', favorite: 'listing-pill-favorite' } as const;

export interface Feature {
	type: 'Feature';
	id?: number | string;
	geometry: { type: string; coordinates: unknown } | null;
	properties: Record<string, unknown> | null;
}

export interface FeatureCollection {
	type: 'FeatureCollection';
	features: Feature[];
}

/** MapLibre types GeoJSON data with the geojson package. The API data has the same form. */
export type SourceData = Parameters<GeoJSONSource['setData']>[0];

export interface ListingColors {
	listing: string;
	legacy: string;
	favorite: string;
	cluster: string;
	halo: string;
	text: string;
	labelText: string;
}

/** Short price text for a map pill: $450K, $1.15M. An unknown price gives an empty text. */
export function priceLabel(v: unknown): string {
	if (typeof v !== 'number' || !Number.isFinite(v) || v <= 0) return '';
	// 999,500 and more round to 1,000K. Show them as millions.
	if (v >= 999_500) return `$${(v / 1_000_000).toFixed(v >= 10_000_000 ? 1 : 2).replace(/\.?0+$/, '')}M`;
	return `$${Math.round(v / 1000)}K`;
}

/** Return the stack key of a point feature, or null for a feature with no point. */
export function stackKey(f: Feature): string | null {
	const c = f.geometry?.type === 'Point' ? (f.geometry.coordinates as number[]) : null;
	if (!c || c.length < 2 || !Number.isFinite(c[0]) || !Number.isFinite(c[1])) return null;
	return `${c[0].toFixed(STACK_DECIMALS)},${c[1].toFixed(STACK_DECIMALS)}`;
}

export function featureId(f: Feature): number {
	return Number(f.id ?? f.properties?.id);
}

/**
 * Add the map properties to each listing: stack_key, stack_n, stack_rank, price_label, fav and rank.
 * The first listing of a stack (stack_rank 0) carries the stack dot. The others draw nothing alone.
 * A favorite in a stack is the first listing of the stack, so that the stack dot is gold.
 * rank is the collision order of the price pills: favorites first, then by price (high first).
 */
export function prepareListings(fc: FeatureCollection, favorites: ReadonlySet<number>): FeatureCollection {
	const groups = new Map<string, { n: number; fav: boolean }>();
	for (const f of fc.features) {
		const key = stackKey(f);
		if (!key) continue;
		const g = groups.get(key) ?? { n: 0, fav: false };
		g.n++;
		if (favorites.has(featureId(f))) g.fav = true;
		groups.set(key, g);
	}
	const head = new Map<string, number>();
	const features: Feature[] = [];
	const ordered = [...fc.features].sort((a, b) => Number(favorites.has(featureId(b))) - Number(favorites.has(featureId(a))));
	for (const f of ordered) {
		const key = stackKey(f);
		if (!key) continue;
		const r = head.get(key) ?? 0;
		head.set(key, r + 1);
		const id = featureId(f);
		const fav = favorites.has(id);
		const price = typeof f.properties?.list_price === 'number' ? (f.properties.list_price as number) : 0;
		features.push({
			type: 'Feature',
			id,
			geometry: f.geometry,
			properties: {
				...(f.properties ?? {}),
				id,
				stack_key: key,
				stack_n: groups.get(key)?.n ?? 1,
				stack_rank: r,
				price_label: priceLabel(f.properties?.list_price),
				fav,
				rank: pillRank(fav, price)
			}
		});
	}
	return { type: 'FeatureCollection', features };
}

/** Collision order of a price pill. A lower value places first: favorites, then the higher prices. */
export function pillRank(fav: boolean, price: number): number {
	const p = Number.isFinite(price) && price > 0 ? Math.min(price, 99_999_999) : 0;
	return (fav ? 0 : 100_000_000) + (99_999_999 - p);
}

/** Return the ids of the listings in one stack. A favorite comes first. */
export function stackIds(fc: FeatureCollection, key: string): number[] {
	return fc.features.filter((f) => f.properties?.stack_key === key).map(featureId);
}

/** The source of the listings. It has no cluster option: the map shows each listing as a dot. */
export function listingSource(data: FeatureCollection) {
	return { type: 'geojson' as const, data: data as SourceData, cluster: false };
}

const STACK_HEAD = ['==', ['get', 'stack_rank'], 0];
const IS_STACK = ['>', ['get', 'stack_n'], 1];
const SINGLE = ['==', ['get', 'stack_n'], 1];
const FAV = ['==', ['get', 'fav'], true];
const LEGACY = ['==', ['get', 'legacy'], true];

function zoomStops(stops: [number, number][]): unknown[] {
	return ['interpolate', ['linear'], ['zoom'], ...stops.flat()];
}

/** The layer specs of the listings, bottom layer first. */
export function listingLayerSpecs(visible: boolean, colors: ListingColors): Record<string, unknown>[] {
	const visibility = visible ? 'visible' : 'none';
	return [
		{
			id: 'listings-dots',
			type: 'circle',
			source: LISTINGS,
			filter: STACK_HEAD,
			layout: { visibility },
			paint: {
				'circle-color': ['case', FAV, colors.favorite, LEGACY, colors.legacy, colors.listing],
				'circle-radius': zoomStops(DOT_RADIUS_STOPS),
				'circle-stroke-color': colors.halo,
				'circle-stroke-width': zoomStops([
					[6, 0.5],
					[10, 1],
					[13, 1.5]
				])
			}
		},
		{
			id: 'listings-stacks',
			type: 'circle',
			source: LISTINGS,
			minzoom: PRICE_ZOOM,
			filter: ['all', STACK_HEAD, IS_STACK],
			layout: { visibility },
			paint: {
				'circle-color': ['case', FAV, colors.favorite, colors.cluster],
				'circle-radius': ['step', ['get', 'stack_n'], 11, 10, 13, 50, 15],
				'circle-stroke-color': colors.halo,
				'circle-stroke-width': 2
			}
		},
		{
			id: 'listings-stack-count',
			type: 'symbol',
			source: LISTINGS,
			minzoom: PRICE_ZOOM,
			filter: ['all', STACK_HEAD, IS_STACK],
			layout: {
				visibility,
				'text-field': ['to-string', ['get', 'stack_n']],
				'text-font': ['Noto Sans Regular'],
				'text-size': 12,
				'text-allow-overlap': true
			},
			paint: { 'text-color': colors.text }
		},
		{
			id: 'listings-price',
			type: 'symbol',
			source: LISTINGS,
			minzoom: PRICE_ZOOM,
			filter: ['all', STACK_HEAD, SINGLE, ['!=', ['get', 'price_label'], '']],
			layout: {
				visibility,
				'symbol-sort-key': ['get', 'rank'],
				'text-field': ['get', 'price_label'],
				'text-font': ['Noto Sans Regular'],
				'text-size': 12,
				'text-anchor': 'bottom',
				// The pointer tip of the pill stops just above the dot.
				'text-offset': [0, -1.25],
				'text-padding': 2,
				'text-allow-overlap': false,
				'icon-image': ['case', FAV, PILL_IMAGES.favorite, LEGACY, PILL_IMAGES.legacy, PILL_IMAGES.listing],
				'icon-text-fit': 'both',
				'icon-text-fit-padding': [2, 6, 1, 6],
				'icon-anchor': 'bottom',
				'icon-allow-overlap': false
			},
			paint: { 'text-color': ['case', FAV, PILL_TEXT_FAVORITE, PILL_TEXT] }
		}
	];
}

// --------------------------------------------------------------------------------------- pill images

/** Pill size in CSS pixels. The body is a rounded box. The pointer is a small triangle under its middle. */
const PILL = { w: 34, body: 20, pointer: 5, radius: 10, pointerHalf: 4 } as const;
const RATIO = 2;

/** Stretch zones and content box of the pill image, in image pixels (CSS pixels times RATIO). */
export function pillMetrics() {
	const { w, body, radius, pointerHalf } = PILL;
	const mid = w / 2;
	return {
		width: w * RATIO,
		height: (body + PILL.pointer) * RATIO,
		// Two zones: the pointer in the middle keeps its width.
		stretchX: [
			[radius * RATIO, (mid - pointerHalf - 1) * RATIO],
			[(mid + pointerHalf + 1) * RATIO, (w - radius) * RATIO]
		] as [number, number][],
		stretchY: [[(body / 2 - 1) * RATIO, (body / 2 + 1) * RATIO]] as [number, number][],
		content: [radius * RATIO, 3 * RATIO, (w - radius) * RATIO, (body - 3) * RATIO] as [number, number, number, number]
	};
}

/** Draw one pill image: a rounded box with a white edge and a pointer. Returns null when no canvas exists. */
function pillImage(fill: string, edge: string): ImageData | null {
	if (typeof document === 'undefined') return null;
	const m = pillMetrics();
	const canvas = document.createElement('canvas');
	canvas.width = m.width;
	canvas.height = m.height;
	const ctx = canvas.getContext('2d');
	if (!ctx) return null;
	ctx.scale(RATIO, RATIO);
	const { w, body, pointer, radius, pointerHalf } = PILL;
	const inset = 1;
	const mid = w / 2;
	const r = radius - inset;
	ctx.beginPath();
	ctx.moveTo(inset + r, inset);
	ctx.lineTo(w - inset - r, inset);
	ctx.arc(w - inset - r, inset + r, r, -Math.PI / 2, Math.PI / 2);
	ctx.lineTo(mid + pointerHalf, body - inset);
	ctx.lineTo(mid, body + pointer - inset);
	ctx.lineTo(mid - pointerHalf, body - inset);
	ctx.lineTo(inset + r, body - inset);
	ctx.arc(inset + r, inset + r, r, Math.PI / 2, (3 * Math.PI) / 2);
	ctx.closePath();
	ctx.fillStyle = fill;
	ctx.fill();
	ctx.lineWidth = 1.5;
	ctx.strokeStyle = edge;
	ctx.stroke();
	return ctx.getImageData(0, 0, m.width, m.height);
}

/** Add (or replace) the three pill images. A theme change gives new colors. */
export function addPillImages(map: MapLibreMap, colors: ListingColors): void {
	const m = pillMetrics();
	const opts = { pixelRatio: RATIO, stretchX: m.stretchX, stretchY: m.stretchY, content: m.content };
	const fills: [string, string][] = [
		[PILL_IMAGES.listing, colors.listing],
		[PILL_IMAGES.legacy, colors.legacy],
		[PILL_IMAGES.favorite, colors.favorite]
	];
	for (const [id, fill] of fills) {
		const img = pillImage(fill, colors.halo);
		if (!img) continue;
		if (map.hasImage(id)) map.removeImage(id);
		map.addImage(id, img, opts);
	}
}

/** Add the listing source, the pill images and the layers. Call this after each style load, because setStyle removes them. */
export function addListingLayers(map: MapLibreMap, data: FeatureCollection, visible: boolean, colors: ListingColors): void {
	if (!map.getSource(LISTINGS)) map.addSource(LISTINGS, listingSource(data));
	addPillImages(map, colors);
	if (map.getLayer('listings-dots')) return;
	for (const spec of listingLayerSpecs(visible, colors)) map.addLayer(spec as never);
}
