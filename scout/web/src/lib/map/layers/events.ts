// Event layer of the map (PLAN.md section 9.3, work package UI-02).
//
// - The API gives one pin for each series in the date window (GET /api/events.geojson).
//   A series with more than one date shows its date count on the pin.
// - A cancelled series pin is gray.
// - Many series can share one venue point. A tap opens the list of each pin under the finger.
// - No layer draws a photo. The event image URL is never used.
import type { GeoJSONSource, Map as MapLibreMap } from 'maplibre-gl';
import type { FeatureCollection, SourceData } from '../layers';

export const EVENTS = 'events';
export const EVENT_LABEL_ZOOM = 14;
export const EVENT_COLOR = '#0284c7';
export const EVENT_CANCELLED_COLOR = '#9ca3af';

export const EVENT_LAYERS = ['events-points', 'events-count', 'events-labels'];
export const EVENT_CLICK_LAYERS = ['events-points'];

export interface EventColors {
	halo: string;
	labelText: string;
}

export function readEventColors(): EventColors {
	const css = getComputedStyle(document.documentElement);
	const v = (name: string, fallback: string) => css.getPropertyValue(name).trim() || fallback;
	return { halo: v('--surface', '#ffffff'), labelText: v('--text', '#1d1f22') };
}

/** Add the event source and layers. Call this after each style load, because setStyle removes them. */
export function addEventLayers(map: MapLibreMap, data: FeatureCollection, visible: boolean, colors: EventColors): void {
	if (!map.getSource(EVENTS)) map.addSource(EVENTS, { type: 'geojson', data: data as SourceData });
	if (map.getLayer('events-points')) return;
	const visibility = (visible ? 'visible' : 'none') as 'visible' | 'none';
	map.addLayer({
		id: 'events-points',
		type: 'circle',
		source: EVENTS,
		layout: { visibility },
		paint: {
			'circle-color': ['case', ['==', ['get', 'status'], 'cancelled'], EVENT_CANCELLED_COLOR, EVENT_COLOR],
			'circle-radius': ['case', ['>', ['get', 'count'], 1], 10, 7],
			'circle-stroke-color': colors.halo,
			'circle-stroke-width': 2
		}
	});
	map.addLayer({
		id: 'events-count',
		type: 'symbol',
		source: EVENTS,
		filter: ['>', ['get', 'count'], 1],
		layout: {
			visibility,
			'text-field': ['to-string', ['get', 'count']],
			'text-font': ['Noto Sans Regular'],
			'text-size': 11,
			'text-allow-overlap': true
		},
		paint: { 'text-color': '#ffffff' }
	});
	map.addLayer({
		id: 'events-labels',
		type: 'symbol',
		source: EVENTS,
		minzoom: EVENT_LABEL_ZOOM,
		layout: {
			visibility,
			'text-field': ['get', 'title'],
			'text-font': ['Noto Sans Regular'],
			'text-size': 11,
			'text-anchor': 'top',
			'text-offset': [0, 0.9],
			'text-max-width': 10,
			'text-optional': true
		},
		paint: { 'text-color': colors.labelText, 'text-halo-color': colors.halo, 'text-halo-width': 1.5 }
	});
}

export function setEventData(map: MapLibreMap, data: FeatureCollection): void {
	(map.getSource(EVENTS) as GeoJSONSource | undefined)?.setData(data as SourceData);
}
