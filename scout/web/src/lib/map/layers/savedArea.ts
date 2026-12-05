// Outline of the selected Saved Area on the map (stream S5). It draws below the listing markers and takes no tap.
import type { GeoJSONSource, Map as MapLibreMap } from 'maplibre-gl';
import type { FeatureCollection, SourceData } from './listings';

export const SAVED_AREA = 'saved-area';
export const SAVED_AREA_LAYERS = ['saved-area-fill', 'saved-area-line'];

export function readSavedAreaColor(): string {
	const v = getComputedStyle(document.documentElement).getPropertyValue('--accent').trim();
	return v || '#1f6f5c';
}

export function addSavedAreaLayers(map: MapLibreMap, data: FeatureCollection, color: string): void {
	if (!map.getSource(SAVED_AREA)) map.addSource(SAVED_AREA, { type: 'geojson', data: data as SourceData });
	if (map.getLayer('saved-area-line')) return;
	map.addLayer({ id: 'saved-area-fill', type: 'fill', source: SAVED_AREA, paint: { 'fill-color': color, 'fill-opacity': 0.05 } });
	map.addLayer({
		id: 'saved-area-line',
		type: 'line',
		source: SAVED_AREA,
		layout: { 'line-join': 'round' },
		paint: { 'line-color': color, 'line-width': 2.5, 'line-opacity': 0.9 }
	});
}

export function setSavedAreaData(map: MapLibreMap, data: FeatureCollection): void {
	(map.getSource(SAVED_AREA) as GeoJSONSource | undefined)?.setData(data as SourceData);
}
