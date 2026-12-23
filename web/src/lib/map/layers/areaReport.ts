// Area report layer of the map (work package AI-8b, subsystem-area-intel.md section 3.2).
// The map draws the parcel polygon and the report items of the open listing.
// The features come from GET /api/listings/{id}/area-report/{rid}/features. No layer draws a photo.
// The layers take no tap. A tap on the map goes to the layers below and above as before.
import type { ExpressionSpecification, GeoJSONSource, Map as MapLibreMap } from 'maplibre-gl';
import type { FeatureCollection, SourceData } from '../layers';

export const AREA_REPORT = 'area-report';
export const AREA_REPORT_LAYERS = [
	'area-report-item-fill',
	'area-report-item-line',
	'area-report-parcel-fill',
	'area-report-parcel-line',
	'area-report-item-point'
];

export interface AreaReportColors {
	parcel: string;
	permit: string;
	activity: string;
	plan: string;
	halo: string;
}

export function readAreaReportColors(): AreaReportColors {
	const css = getComputedStyle(document.documentElement);
	const v = (name: string, fallback: string) => css.getPropertyValue(name).trim() || fallback;
	return {
		parcel: v('--accent', '#1f6f5c'),
		permit: v('--report-permit', '#0369a1'),
		activity: v('--report-activity', '#d97706'),
		plan: v('--report-plan', '#7c3aed'),
		halo: v('--surface', '#ffffff')
	};
}

/** Return the features that the layer draws. The listing point already has its own pin. */
export function reportOverlay(fc: FeatureCollection | null): FeatureCollection {
	const features = (fc?.features ?? []).filter((f) => f.properties?.item_type !== 'listing' && !!f.geometry);
	return { type: 'FeatureCollection', features };
}

/** Add the report source and layers. Call this after each style load, because setStyle removes them. */
export function addAreaReportLayers(map: MapLibreMap, data: FeatureCollection, colors: AreaReportColors): void {
	if (!map.getSource(AREA_REPORT)) map.addSource(AREA_REPORT, { type: 'geojson', data: data as SourceData });
	if (map.getLayer('area-report-parcel-line')) return;
	const itemColor: ExpressionSpecification = ['match', ['get', 'item_type'], 'permit', colors.permit, 'plan', colors.plan, colors.activity];
	const isParcel: ExpressionSpecification = ['==', ['get', 'item_type'], 'parcel'];
	const isItem: ExpressionSpecification = ['!=', ['get', 'item_type'], 'parcel'];
	// A multi geometry can give the type name with the prefix "Multi".
	const type = (t: string): ExpressionSpecification => ['in', ['geometry-type'], ['literal', [t, `Multi${t}`]]];
	map.addLayer({
		id: 'area-report-item-fill',
		type: 'fill',
		source: AREA_REPORT,
		filter: ['all', isItem, type('Polygon')],
		paint: { 'fill-color': itemColor, 'fill-opacity': 0.15 }
	});
	map.addLayer({
		id: 'area-report-item-line',
		type: 'line',
		source: AREA_REPORT,
		filter: ['all', isItem, ['!', type('Point')]],
		layout: { 'line-cap': 'round', 'line-join': 'round' },
		paint: { 'line-color': itemColor, 'line-width': ['interpolate', ['linear'], ['zoom'], 10, 2, 16, 5], 'line-opacity': 0.85 }
	});
	map.addLayer({
		id: 'area-report-parcel-fill',
		type: 'fill',
		source: AREA_REPORT,
		filter: isParcel,
		paint: { 'fill-color': colors.parcel, 'fill-opacity': 0.2 }
	});
	map.addLayer({
		id: 'area-report-parcel-line',
		type: 'line',
		source: AREA_REPORT,
		filter: isParcel,
		paint: { 'line-color': colors.parcel, 'line-width': 2.5 }
	});
	map.addLayer({
		id: 'area-report-item-point',
		type: 'circle',
		source: AREA_REPORT,
		filter: ['all', isItem, type('Point')],
		paint: {
			'circle-color': itemColor,
			'circle-radius': ['interpolate', ['linear'], ['zoom'], 10, 4, 16, 7],
			'circle-stroke-color': colors.halo,
			'circle-stroke-width': 1.5
		}
	});
}

export function setAreaReportData(map: MapLibreMap, data: FeatureCollection): void {
	(map.getSource(AREA_REPORT) as GeoJSONSource | undefined)?.setData(data as SourceData);
}
