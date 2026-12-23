// Overlay layers: listings (lib/map/layers/listings.ts) and campgrounds (PLAN.md section 9.3).
// No layer draws a photo. The filter sheet removes out-of-band rows and builder plans before the map gets them.
import type { Map as MapLibreMap } from 'maplibre-gl';
import { addListingLayers, LISTING_CLICK_LAYERS, type FeatureCollection, type SourceData } from './layers/listings';

export { LISTING_LAYERS, LISTINGS, type Feature, type FeatureCollection, type SourceData } from './layers/listings';

export const CAMPGROUNDS = 'campgrounds';

export const CAMPGROUND_LAYERS = ['campgrounds-points'];
export const CLICK_LAYERS = [...LISTING_CLICK_LAYERS, 'campgrounds-points'];

export const EMPTY: FeatureCollection = { type: 'FeatureCollection', features: [] };

export interface LayerColors {
	listing: string;
	legacy: string;
	favorite: string;
	campground: string;
	cluster: string;
	halo: string;
	text: string;
	labelText: string;
}

export function readColors(): LayerColors {
	const css = getComputedStyle(document.documentElement);
	const v = (name: string, fallback: string) => css.getPropertyValue(name).trim() || fallback;
	return {
		listing: v('--listing', '#c2410c'),
		legacy: v('--listing-legacy', '#8a6f5c'),
		favorite: v('--favorite', '#d4a017'),
		campground: v('--campground', '#2f7d32'),
		cluster: v('--cluster', '#1f6f5c'),
		halo: v('--surface', '#ffffff'),
		text: v('--accent-text', '#ffffff'),
		labelText: v('--text', '#1b1b1b')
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
	addListingLayers(map, data.listings, visible.listings, colors);
}

export function setGroupVisible(map: MapLibreMap, ids: string[], on: boolean): void {
	for (const id of ids) {
		if (map.getLayer(id)) map.setLayoutProperty(id, 'visibility', on ? 'visible' : 'none');
	}
}

/** Count the listings in a collection, and the legacy ones. */
export function listingCounts(fc: FeatureCollection): { shown: number; legacy: number } {
	let legacy = 0;
	for (const f of fc.features) if (f.properties?.legacy === true) legacy++;
	return { shown: fc.features.length, legacy };
}

