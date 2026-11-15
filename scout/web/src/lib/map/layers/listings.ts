// Listing layer of the map (PLAN.md section 9.3, work package UI-01).
//
// - Clusters with a count label at low zoom.
// - Stacks: listings at the same point (condo buildings, legacy rows with one shared point) never split into
//   separate circles. One circle shows the stack count at each zoom. A tap opens the list of the stack.
// - Single listings: a circle, gold for a favorite. A price label at street zoom.
// - No layer draws a photo.
// The filter sheet (lib/listing/filters.ts) removes rows before this module sees them.
import type { GeoJSONSource, Map as MapLibreMap } from 'maplibre-gl';

export const LISTINGS = 'listings';

/** Clusters stop above this zoom. Single circles and stacks show from the next zoom. */
export const CLUSTER_MAX_ZOOM = 13;
/** Price labels show from this zoom (street zoom). */
export const STREET_ZOOM = 14;
/** Two listings closer than this (in degrees, about 1 m) share one stack. */
const STACK_DECIMALS = 5;

export const LISTING_LAYERS = [
	'listings-clusters',
	'listings-cluster-count',
	'listings-stacks',
	'listings-stack-count',
	'listings-points',
	'listings-price'
];
/** Layers that take a tap, top layer first. */
export const LISTING_CLICK_LAYERS = ['listings-stacks', 'listings-points', 'listings-clusters'];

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

/** Short price text for a map label: $450k, $1.15M. An unknown price gives an empty text. */
export function priceLabel(v: unknown): string {
	if (typeof v !== 'number' || !Number.isFinite(v) || v <= 0) return '';
	// 999,500 and more round to 1,000k. Show them as millions.
	if (v >= 999_500) return `$${(v / 1_000_000).toFixed(v >= 10_000_000 ? 1 : 2).replace(/\.?0+$/, '')}M`;
	return `$${Math.round(v / 1000)}k`;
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
 * Add the map properties to each listing: stack_key, stack_n, stack_rank, price_label and fav.
 * The first listing of a stack (stack_rank 0) carries the stack circle. The others draw nothing alone,
 * but each one still counts in the clusters.
 */
export function prepareListings(fc: FeatureCollection, favorites: ReadonlySet<number>): FeatureCollection {
	const groups = new Map<string, number>();
	for (const f of fc.features) {
		const key = stackKey(f);
		if (key) groups.set(key, (groups.get(key) ?? 0) + 1);
	}
	const rank = new Map<string, number>();
	const features: Feature[] = [];
	for (const f of fc.features) {
		const key = stackKey(f);
		if (!key) continue;
		const r = rank.get(key) ?? 0;
		rank.set(key, r + 1);
		const id = featureId(f);
		features.push({
			type: 'Feature',
			id,
			geometry: f.geometry,
			properties: {
				...(f.properties ?? {}),
				id,
				stack_key: key,
				stack_n: groups.get(key) ?? 1,
				stack_rank: r,
				price_label: priceLabel(f.properties?.list_price),
				fav: favorites.has(id)
			}
		});
	}
	return { type: 'FeatureCollection', features };
}

/** Return the ids of the listings in one stack, in the order of the data. */
export function stackIds(fc: FeatureCollection, key: string): number[] {
	return fc.features.filter((f) => f.properties?.stack_key === key).map(featureId);
}

const IS_CLUSTER = ['has', 'point_count'];
const NOT_CLUSTER = ['!', ['has', 'point_count']];
const STACK_HEAD = ['==', ['get', 'stack_rank'], 0];

/** Add the listing source and layers. Call this after each style load, because setStyle removes them. */
export function addListingLayers(map: MapLibreMap, data: FeatureCollection, visible: boolean, colors: ListingColors): void {
	if (!map.getSource(LISTINGS)) {
		map.addSource(LISTINGS, {
			type: 'geojson',
			data: data as SourceData,
			cluster: true,
			clusterRadius: 48,
			clusterMaxZoom: CLUSTER_MAX_ZOOM
		});
	}
	if (map.getLayer('listings-clusters')) return;
	const visibility = (visible ? 'visible' : 'none') as 'visible' | 'none';
	const countText = {
		'text-font': ['Noto Sans Regular'],
		'text-size': 12,
		// Each count shows, also where it overlaps another count. The counts hide basemap labels below them.
		'text-allow-overlap': true
	};
	map.addLayer({
		id: 'listings-clusters',
		type: 'circle',
		source: LISTINGS,
		filter: IS_CLUSTER as never,
		layout: { visibility },
		paint: {
			'circle-color': colors.cluster,
			'circle-opacity': 0.9,
			'circle-radius': ['step', ['get', 'point_count'], 14, 25, 18, 100, 23, 500, 28],
			'circle-stroke-color': colors.halo,
			'circle-stroke-width': 2
		}
	});
	map.addLayer({
		id: 'listings-stacks',
		type: 'circle',
		source: LISTINGS,
		filter: ['all', NOT_CLUSTER, STACK_HEAD, ['>', ['get', 'stack_n'], 1]] as never,
		layout: { visibility },
		paint: {
			'circle-color': ['case', ['==', ['get', 'fav'], true], colors.favorite, colors.cluster],
			'circle-opacity': 0.9,
			'circle-radius': ['step', ['get', 'stack_n'], 13, 10, 16, 50, 19],
			'circle-stroke-color': colors.halo,
			'circle-stroke-width': 3
		}
	});
	map.addLayer({
		id: 'listings-points',
		type: 'circle',
		source: LISTINGS,
		filter: ['all', NOT_CLUSTER, STACK_HEAD, ['==', ['get', 'stack_n'], 1]] as never,
		layout: { visibility },
		paint: {
			'circle-color': [
				'case',
				['==', ['get', 'fav'], true],
				colors.favorite,
				['==', ['get', 'legacy'], true],
				colors.legacy,
				colors.listing
			],
			'circle-radius': ['interpolate', ['linear'], ['zoom'], 8, 5, 15, 9],
			'circle-stroke-color': colors.halo,
			'circle-stroke-width': ['case', ['==', ['get', 'fav'], true], 3, 2]
		}
	});
	// The labels come after each circle layer, so that no circle covers a count.
	map.addLayer({
		id: 'listings-cluster-count',
		type: 'symbol',
		source: LISTINGS,
		filter: IS_CLUSTER as never,
		layout: { visibility, ...countText, 'text-field': ['get', 'point_count_abbreviated'] } as never,
		paint: { 'text-color': colors.text }
	});
	map.addLayer({
		id: 'listings-stack-count',
		type: 'symbol',
		source: LISTINGS,
		filter: ['all', NOT_CLUSTER, STACK_HEAD, ['>', ['get', 'stack_n'], 1]] as never,
		layout: { visibility, ...countText, 'text-field': ['to-string', ['get', 'stack_n']] } as never,
		paint: { 'text-color': colors.text }
	});
	map.addLayer({
		id: 'listings-price',
		type: 'symbol',
		source: LISTINGS,
		minzoom: STREET_ZOOM,
		filter: ['all', NOT_CLUSTER, STACK_HEAD, ['==', ['get', 'stack_n'], 1], ['!=', ['get', 'price_label'], '']] as never,
		layout: {
			visibility,
			'text-field': ['get', 'price_label'],
			'text-font': ['Noto Sans Regular'],
			'text-size': 12,
			'text-anchor': 'bottom',
			'text-offset': [0, -0.9],
			'text-padding': 1
		},
		paint: { 'text-color': colors.labelText, 'text-halo-color': colors.halo, 'text-halo-width': 1.5 }
	});
}
