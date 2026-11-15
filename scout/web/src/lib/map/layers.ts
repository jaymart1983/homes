// Overlay layers: listings (phase 0: legacy rows) and campgrounds (PLAN.md section 9.3).
// No layer draws a photo. Out-of-band listings (in_band = false) are hidden before clustering.
import type { FilterSpecification, GeoJSONSource, Map as MapLibreMap } from 'maplibre-gl';

export const LISTINGS = 'listings';
export const CAMPGROUNDS = 'campgrounds';

export const LISTING_LAYERS = ['listings-clusters', 'listings-cluster-count', 'listings-points'];
export const CAMPGROUND_LAYERS = ['campgrounds-points'];
export const CLICK_LAYERS = ['listings-clusters', 'listings-points', 'campgrounds-points'];

/** Hide a listing only when in_band is false. A null value (unknown band) stays visible. */
export const IN_BAND_FILTER: FilterSpecification = ['!=', ['get', 'in_band'], false];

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

export const EMPTY: FeatureCollection = { type: 'FeatureCollection', features: [] };

export interface LayerColors {
	listing: string;
	legacy: string;
	campground: string;
	cluster: string;
	halo: string;
	text: string;
}

export function readColors(): LayerColors {
	const css = getComputedStyle(document.documentElement);
	const v = (name: string, fallback: string) => css.getPropertyValue(name).trim() || fallback;
	return {
		listing: v('--listing', '#c2410c'),
		legacy: v('--listing-legacy', '#8a6f5c'),
		campground: v('--campground', '#2f7d32'),
		cluster: v('--cluster', '#1f6f5c'),
		halo: v('--surface', '#ffffff'),
		text: v('--accent-text', '#ffffff')
	};
}

/** Add the sources and layers. Call this after each style load, because setStyle removes them. */
export function addOverlays(
	map: MapLibreMap,
	data: { listings: FeatureCollection; campgrounds: FeatureCollection },
	visible: { listings: boolean; campgrounds: boolean },
	colors: LayerColors
): void {
	if (!map.getSource(CAMPGROUNDS)) {
		map.addSource(CAMPGROUNDS, { type: 'geojson', data: data.campgrounds as SourceData });
	}
	if (!map.getSource(LISTINGS)) {
		map.addSource(LISTINGS, {
			type: 'geojson',
			data: data.listings as SourceData,
			filter: IN_BAND_FILTER,
			cluster: true,
			clusterRadius: 48,
			clusterMaxZoom: 14
		});
	}
	const vis = (on: boolean) => (on ? 'visible' : 'none') as 'visible' | 'none';
	if (!map.getLayer('campgrounds-points')) {
		map.addLayer({
			id: 'campgrounds-points',
			type: 'circle',
			source: CAMPGROUNDS,
			layout: { visibility: vis(visible.campgrounds) },
			paint: {
				'circle-color': colors.campground,
				'circle-radius': ['interpolate', ['linear'], ['zoom'], 6, 4, 14, 8],
				'circle-stroke-color': colors.halo,
				'circle-stroke-width': 2
			}
		});
	}
	if (!map.getLayer('listings-clusters')) {
		map.addLayer({
			id: 'listings-clusters',
			type: 'circle',
			source: LISTINGS,
			filter: ['has', 'point_count'],
			layout: { visibility: vis(visible.listings) },
			paint: {
				'circle-color': colors.cluster,
				'circle-opacity': 0.88,
				'circle-radius': ['step', ['get', 'point_count'], 14, 25, 18, 100, 23, 500, 28],
				'circle-stroke-color': colors.halo,
				'circle-stroke-width': 2
			}
		});
		map.addLayer({
			id: 'listings-cluster-count',
			type: 'symbol',
			source: LISTINGS,
			filter: ['has', 'point_count'],
			layout: {
				visibility: vis(visible.listings),
				'text-field': ['get', 'point_count_abbreviated'],
				'text-font': ['Noto Sans Regular'],
				'text-size': 12,
				'text-allow-overlap': true
			},
			paint: { 'text-color': colors.text }
		});
		map.addLayer({
			id: 'listings-points',
			type: 'circle',
			source: LISTINGS,
			filter: ['!', ['has', 'point_count']],
			layout: { visibility: vis(visible.listings) },
			paint: {
				'circle-color': ['case', ['==', ['get', 'legacy'], true], colors.legacy, colors.listing],
				'circle-radius': ['interpolate', ['linear'], ['zoom'], 8, 5, 15, 9],
				'circle-stroke-color': colors.halo,
				'circle-stroke-width': 2
			}
		});
	}
}

export function setGroupVisible(map: MapLibreMap, ids: string[], on: boolean): void {
	for (const id of ids) {
		if (map.getLayer(id)) map.setLayoutProperty(id, 'visibility', on ? 'visible' : 'none');
	}
}

/** Count the listings that the map can show (in band or unknown band), and the legacy ones. */
export function listingCounts(fc: FeatureCollection): { shown: number; legacy: number; hidden: number } {
	let shown = 0;
	let legacy = 0;
	let hidden = 0;
	for (const f of fc.features) {
		if (f.properties?.in_band === false) {
			hidden++;
			continue;
		}
		shown++;
		if (f.properties?.legacy === true) legacy++;
	}
	return { shown, legacy, hidden };
}
