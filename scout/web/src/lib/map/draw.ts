// Draw an area polygon on the map (stream S5, Saved Areas). No new dependency.
// A click adds a point. A double-click (or the Finish button) closes the polygon.
// The draft draws from a GeoJSON source. The controller removes its layers when it stops.
import type { GeoJSONSource, Map as MapLibreMap, MapMouseEvent } from 'maplibre-gl';
import type { FeatureCollection, SourceData } from './layers/listings';
import type { PolygonGeometry } from './savedAreas';

export const DRAW_SOURCE = 'draw-area';
export const DRAW_LAYERS = ['draw-area-fill', 'draw-area-line', 'draw-area-points'];
/** Two clicks closer than this (pixels) are one point. A double-click sends two clicks at one place. */
const SAME_POINT_PX = 6;

/** Remove each point that repeats the point before it. */
export function dedupe(points: [number, number][], same: (a: [number, number], b: [number, number]) => boolean): [number, number][] {
	const out: [number, number][] = [];
	for (const p of points) if (!out.length || !same(out[out.length - 1], p)) out.push(p);
	return out;
}

/** The closed polygon of the points, or null for fewer than three points. */
export function polygonOf(points: [number, number][]): PolygonGeometry | null {
	if (points.length < 3) return null;
	const ring = points.map((p) => [p[0], p[1]]);
	ring.push([points[0][0], points[0][1]]);
	return { type: 'Polygon', coordinates: [ring] };
}

/** The draft as features: the polygon (from three points), the open line and the points. */
export function draftFeatures(points: [number, number][]): FeatureCollection {
	const features: FeatureCollection['features'] = points.map((p, i) => ({
		type: 'Feature',
		id: i,
		geometry: { type: 'Point', coordinates: p },
		properties: { kind: 'point' }
	}));
	if (points.length >= 2) {
		features.push({ type: 'Feature', geometry: { type: 'LineString', coordinates: points.length >= 3 ? [...points, points[0]] : points }, properties: { kind: 'line' } });
	}
	const poly = polygonOf(points);
	if (poly) features.push({ type: 'Feature', geometry: poly, properties: { kind: 'fill' } });
	return { type: 'FeatureCollection', features };
}

export class DrawController {
	private points: [number, number][] = [];
	private readonly map: MapLibreMap;
	private readonly ondone: (g: PolygonGeometry) => void;
	private readonly onpoints: (n: number) => void;
	private readonly color: string;
	private hadDoubleClickZoom = false;

	constructor(map: MapLibreMap, opts: { color: string; ondone: (g: PolygonGeometry) => void; onpoints: (n: number) => void }) {
		this.map = map;
		this.ondone = opts.ondone;
		this.onpoints = opts.onpoints;
		this.color = opts.color;
		this.hadDoubleClickZoom = map.doubleClickZoom.isEnabled();
		map.doubleClickZoom.disable();
		map.getCanvas().style.cursor = 'crosshair';
		this.addLayers();
		map.on('click', this.onClick);
		map.on('dblclick', this.onDblClick);
	}

	private addLayers(): void {
		const m = this.map;
		if (!m.getSource(DRAW_SOURCE)) m.addSource(DRAW_SOURCE, { type: 'geojson', data: draftFeatures([]) as SourceData });
		if (!m.getLayer('draw-area-fill')) {
			m.addLayer({ id: 'draw-area-fill', type: 'fill', source: DRAW_SOURCE, filter: ['==', ['get', 'kind'], 'fill'], paint: { 'fill-color': this.color, 'fill-opacity': 0.12 } });
			m.addLayer({
				id: 'draw-area-line',
				type: 'line',
				source: DRAW_SOURCE,
				filter: ['==', ['get', 'kind'], 'line'],
				paint: { 'line-color': this.color, 'line-width': 2, 'line-dasharray': [2, 1] }
			});
			m.addLayer({
				id: 'draw-area-points',
				type: 'circle',
				source: DRAW_SOURCE,
				filter: ['==', ['get', 'kind'], 'point'],
				paint: { 'circle-radius': 5, 'circle-color': '#ffffff', 'circle-stroke-color': this.color, 'circle-stroke-width': 2 }
			});
		}
	}

	private update(): void {
		(this.map.getSource(DRAW_SOURCE) as GeoJSONSource | undefined)?.setData(draftFeatures(this.points) as SourceData);
		this.onpoints(this.points.length);
	}

	private same = (a: [number, number], b: [number, number]): boolean => {
		const pa = this.map.project(a);
		const pb = this.map.project(b);
		return Math.hypot(pa.x - pb.x, pa.y - pb.y) < SAME_POINT_PX;
	};

	private onClick = (e: MapMouseEvent): void => {
		this.points = dedupe([...this.points, [e.lngLat.lng, e.lngLat.lat]], this.same);
		this.update();
	};

	private onDblClick = (e: MapMouseEvent): void => {
		e.preventDefault();
		this.finish();
	};

	/** Close the polygon. Returns false when it has fewer than three points. */
	finish(): boolean {
		const poly = polygonOf(dedupe(this.points, this.same));
		if (!poly) return false;
		this.stop();
		this.ondone(poly);
		return true;
	}

	/** Remove the draft and the listeners. */
	stop(): void {
		const m = this.map;
		m.off('click', this.onClick);
		m.off('dblclick', this.onDblClick);
		if (this.hadDoubleClickZoom) m.doubleClickZoom.enable();
		m.getCanvas().style.cursor = '';
		for (const id of DRAW_LAYERS) if (m.getLayer(id)) m.removeLayer(id);
		if (m.getSource(DRAW_SOURCE)) m.removeSource(DRAW_SOURCE);
		this.points = [];
	}
}
