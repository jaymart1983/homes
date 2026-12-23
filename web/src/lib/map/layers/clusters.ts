// Amenity cluster layer of the map (work package AI-11b, subsystem-area-intel.md section 7.6).
// The map draws each cluster as a polygon in the rule color. A tap opens the cluster card.
// The polygons come from POST /api/clusters/query. No layer draws a photo.
import type { GeoJSONSource, Map as MapLibreMap } from 'maplibre-gl';
import type { FeatureCollection, SourceData } from '../layers';

export const AMENITY_CLUSTERS = 'amenity-clusters';
export const AMENITY_CLUSTER_LAYERS = ['amenity-clusters-fill', 'amenity-clusters-line'];
/** The fill takes the tap. It is the lowest tap layer: a listing or a place on a cluster wins. */
export const AMENITY_CLUSTER_CLICK_LAYERS = ['amenity-clusters-fill'];

/** Add the cluster source and layers. Call this after each style load, because setStyle removes them. */
export function addClusterLayers(map: MapLibreMap, data: FeatureCollection, on: boolean, color: string): void {
	if (!map.getSource(AMENITY_CLUSTERS)) {
		map.addSource(AMENITY_CLUSTERS, { type: 'geojson', data: data as SourceData, promoteId: 'id' });
	}
	if (map.getLayer('amenity-clusters-fill')) return;
	const visibility = on ? 'visible' : 'none';
	map.addLayer({
		id: 'amenity-clusters-fill',
		type: 'fill',
		source: AMENITY_CLUSTERS,
		layout: { visibility },
		paint: { 'fill-color': color, 'fill-opacity': ['interpolate', ['linear'], ['zoom'], 9, 0.45, 15, 0.22] }
	});
	map.addLayer({
		id: 'amenity-clusters-line',
		type: 'line',
		source: AMENITY_CLUSTERS,
		layout: { visibility },
		paint: { 'line-color': color, 'line-width': ['interpolate', ['linear'], ['zoom'], 9, 1, 15, 2.5] }
	});
}

export function setClusterData(map: MapLibreMap, data: FeatureCollection): void {
	(map.getSource(AMENITY_CLUSTERS) as GeoJSONSource | undefined)?.setData(data as SourceData);
}

export function setClusterColor(map: MapLibreMap, color: string): void {
	if (map.getLayer('amenity-clusters-fill')) map.setPaintProperty('amenity-clusters-fill', 'fill-color', color);
	if (map.getLayer('amenity-clusters-line')) map.setPaintProperty('amenity-clusters-line', 'line-color', color);
}
