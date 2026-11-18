// Place layers of the map (PLAN.md section 9.3, work package UI-02): daily life places and parks.
//
// - One GeoJSON source for each place category that is on. The page merges them before setData.
// - Clusters at low zoom. Single circles in the category color from the next zoom. Names at street zoom.
// - Status: an open place has the full color. An unknown status has a light fill. A closed place is gray.
// - Campgrounds keep their own layer (lib/map/layers.ts). A tap on a campground opens the same place card.
// - No layer draws a photo. No rating shows (owner decision: no ratings, only the open or closed status).
import type { GeoJSONSource, Map as MapLibreMap } from 'maplibre-gl';
import type { Feature, FeatureCollection, SourceData } from '../layers';
import { isUnverified } from '../../place/location';

export const PLACES = 'places';
export const PLACE_CLUSTER_MAX_ZOOM = 13;
export const PLACE_LABEL_ZOOM = 15;

export const PLACE_LAYERS = ['places-clusters', 'places-cluster-count', 'places-points', 'places-labels'];
/** Layers that take a tap, top layer first. */
export const PLACE_CLICK_LAYERS = ['places-points', 'places-clusters'];

/** Category colors. Each color differs from the listing, cluster and campground colors. */
export const CATEGORY_COLORS: Record<string, string> = {
	restaurant: '#b42318',
	fast_food: '#a16207',
	coffee: '#7c4a1e',
	bar: '#6d28d9',
	wine_bar: '#9d174d',
	brewery: '#0e7490',
	winery: '#831843',
	distillery: '#4338ca',
	grocery: '#4d7c0f',
	shopping: '#475569',
	entertainment: '#db2777',
	park: '#16a34a',
	venue: '#0369a1',
	other: '#6b7280'
};
export const CLOSED_COLOR = '#9ca3af';
const OTHER_COLOR = CATEGORY_COLORS.other;

export function categoryColor(key: string): string {
	return CATEGORY_COLORS[key] ?? OTHER_COLOR;
}

export interface PlaceColors {
	halo: string;
	text: string;
	labelText: string;
	cluster: string;
}

export function readPlaceColors(): PlaceColors {
	const css = getComputedStyle(document.documentElement);
	const v = (name: string, fallback: string) => css.getPropertyValue(name).trim() || fallback;
	return {
		halo: v('--surface', '#ffffff'),
		text: '#ffffff',
		labelText: v('--text', '#1d1f22'),
		cluster: v('--place-cluster', '#57534e')
	};
}

/**
 * Merge the loaded collections of the categories that are on into one collection.
 * hideClosed removes each place with the status "closed". A place of the location class suspect shows
 * only with showUnverified. A place that a person hid on this page ("Wrong location") never shows.
 * Each feature keeps its id.
 */
export function mergePlaces(
	loaded: Readonly<Record<string, FeatureCollection>>,
	on: readonly string[],
	hideClosed: boolean,
	showUnverified = false
): FeatureCollection {
	const features: Feature[] = [];
	for (const key of on) {
		const fc = loaded[key];
		if (!fc) continue;
		for (const f of fc.features) {
			if (hideClosed && f.properties?.status === 'closed') continue;
			if (f.properties?.hidden === true) continue;
			if (!showUnverified && isUnverified(f.properties)) continue;
			features.push(f);
		}
	}
	return { type: 'FeatureCollection', features };
}

/** Return the collection with the page-local hidden mark of one place set or cleared. */
export function withHidden(fc: FeatureCollection, id: number, hidden: boolean): FeatureCollection {
	let hit = false;
	const features = fc.features.map((f) => {
		if (Number(f.id ?? f.properties?.id) !== id) return f;
		hit = true;
		return { ...f, properties: { ...(f.properties ?? {}), hidden } };
	});
	return hit ? { type: 'FeatureCollection', features } : fc;
}

/** Return a copy of the collection where the place with this id has the new status. */
export function withStatus(fc: FeatureCollection, id: number, status: string): FeatureCollection {
	let hit = false;
	const features = fc.features.map((f) => {
		if (Number(f.id ?? f.properties?.id) !== id) return f;
		hit = true;
		return { ...f, properties: { ...(f.properties ?? {}), status } };
	});
	return hit ? { type: 'FeatureCollection', features } : fc;
}

function colorExpression(): unknown {
	const match: unknown[] = ['match', ['get', 'category']];
	for (const [key, color] of Object.entries(CATEGORY_COLORS)) match.push(key, color);
	match.push(OTHER_COLOR);
	return ['case', ['==', ['get', 'status'], 'closed'], CLOSED_COLOR, match];
}

const IS_CLUSTER = ['has', 'point_count'];
const NOT_CLUSTER = ['!', ['has', 'point_count']];

/** Add the place source and layers. Call this after each style load, because setStyle removes them. */
export function addPlaceLayers(map: MapLibreMap, data: FeatureCollection, colors: PlaceColors): void {
	if (!map.getSource(PLACES)) {
		map.addSource(PLACES, {
			type: 'geojson',
			data: data as SourceData,
			cluster: true,
			clusterRadius: 40,
			clusterMaxZoom: PLACE_CLUSTER_MAX_ZOOM
		});
	}
	if (map.getLayer('places-clusters')) return;
	map.addLayer({
		id: 'places-clusters',
		type: 'circle',
		source: PLACES,
		filter: IS_CLUSTER as never,
		paint: {
			'circle-color': colors.cluster,
			'circle-opacity': 0.85,
			'circle-radius': ['step', ['get', 'point_count'], 11, 25, 14, 100, 18],
			'circle-stroke-color': colors.halo,
			'circle-stroke-width': 1.5
		}
	});
	map.addLayer({
		id: 'places-points',
		type: 'circle',
		source: PLACES,
		filter: NOT_CLUSTER as never,
		paint: {
			'circle-color': colorExpression() as never,
			// An unknown status gets a light fill and a full ring. An open place gets a full fill.
			'circle-opacity': ['match', ['get', 'status'], 'unknown', 0.35, 'closed', 0.7, 0.95],
			'circle-radius': ['interpolate', ['linear'], ['zoom'], 10, 4, 16, 7],
			'circle-stroke-color': ['match', ['get', 'status'], 'unknown', colorExpression() as never, colors.halo] as never,
			'circle-stroke-width': 1.5
		}
	});
	map.addLayer({
		id: 'places-cluster-count',
		type: 'symbol',
		source: PLACES,
		filter: IS_CLUSTER as never,
		layout: {
			'text-field': ['get', 'point_count_abbreviated'],
			'text-font': ['Noto Sans Regular'],
			'text-size': 11,
			'text-allow-overlap': true
		},
		paint: { 'text-color': colors.text }
	});
	map.addLayer({
		id: 'places-labels',
		type: 'symbol',
		source: PLACES,
		minzoom: PLACE_LABEL_ZOOM,
		filter: NOT_CLUSTER as never,
		layout: {
			'text-field': ['get', 'name'],
			'text-font': ['Noto Sans Regular'],
			'text-size': 11,
			'text-anchor': 'top',
			'text-offset': [0, 0.7],
			'text-max-width': 9,
			'text-optional': true
		},
		paint: { 'text-color': colors.labelText, 'text-halo-color': colors.halo, 'text-halo-width': 1.5 }
	});
}

export function setPlaceData(map: MapLibreMap, data: FeatureCollection): void {
	(map.getSource(PLACES) as GeoJSONSource | undefined)?.setData(data as SourceData);
}
