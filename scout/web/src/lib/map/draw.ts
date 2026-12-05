// Draw an area polygon on the map (stream S5, Saved Areas). No new dependency.
// A click adds a point. A double-click, a click on the first point or the Finish button closes the polygon.
// Owner, 2026-11-18: each new segment snaps to a nearby road, path, river or shoreline of the basemap
// (snap.ts). It follows that line between the two clicks, and the new point moves onto the line. With no line
// near both clicks, the segment is straight. The Snap / Straight switch applies to the next segments. A snapped
// segment has a small button that makes it straight. Undo removes the last point.
// The ring is checked on each change: a segment that crosses another one draws red, and the bar offers to make
// it straight. There is no point limit other than MAX_AREA_POINTS for the whole ring.
// While the draw mode is on, the cursor is a crosshair and no other layer takes a hover or a click. Near the
// first point (from three points) the cursor is a pointer: a click there closes the shape.
// The draft draws from a GeoJSON source. The controller removes its layers and buttons when it stops.
import type { GeoJSONSource, Map as MapLibreMap, MapGeoJSONFeature, MapMouseEvent } from 'maplibre-gl';
import type { FeatureCollection, SourceData } from './layers/listings';
import type { PolygonGeometry } from './savedAreas';
import { capRing, cleanRing, firstCrossing, snapSegment, SNAP_DEFAULTS, type Pt } from './snap';

export const DRAW_SOURCE = 'draw-area';
export const DRAW_LAYERS = ['draw-area-fill', 'draw-area-line', 'draw-area-points'];
/** Two clicks closer than this (pixels) are one point. A double-click sends two clicks at one place. */
const SAME_POINT_PX = 6;
/** A click closer than this (pixels) to the first point closes the polygon. */
export const CLOSE_PX = 10;
/** The time for the path search of one snap (ms). A slower search gives a straight segment. */
const SNAP_BUDGET_MS = 40;
/** The line features of one snap, at most. */
const MAX_FEATURES = 400;
/** The points of a drawn area, at most (scout.core.saved_areas.MAX_VERTICES). */
export const MAX_AREA_POINTS = 2000;
/** The class of the straight buttons. A click on one does not add a point. */
export const STRAIGHT_CLASS = 'draw-straight';
/** The line color of a segment that crosses another one. */
const BAD_COLOR = '#d93025';

export type LngLat = [number, number];

/** The points between two clicked points. Empty for a straight segment. */
export interface Segment {
	path: LngLat[];
	snapped: boolean;
}

/** Remove each point that repeats the point before it. */
export function dedupe(points: [number, number][], same: (a: [number, number], b: [number, number]) => boolean): [number, number][] {
	const out: [number, number][] = [];
	for (const p of points) if (!out.length || !same(out[out.length - 1], p)) out.push(p);
	return out;
}

/** The open line of the points with the inner points of each segment. segments[i] joins points i and i + 1. */
export function lineOf(points: LngLat[], segments: Segment[] = []): LngLat[] {
	const out: LngLat[] = [];
	points.forEach((p, i) => {
		out.push(p);
		if (i < points.length - 1) out.push(...(segments[i]?.path ?? []));
	});
	return out;
}

/**
 * The closed ring of the points and the segment of each piece (tags[k]: the segment of piece k -> k + 1).
 * The closing segment (last point to the first point) has the index points.length - 1.
 */
export function ringOf(points: LngLat[], segments: Segment[] = [], closing: LngLat[] = []): { ring: LngLat[]; tags: number[] } {
	const ring: LngLat[] = [];
	const tags: number[] = [];
	points.forEach((p, i) => {
		const inner = i < points.length - 1 ? (segments[i]?.path ?? []) : closing;
		for (const q of [p, ...inner]) {
			ring.push(q);
			tags.push(i);
		}
	});
	if (points.length) ring.push(points[0]);
	return { ring, tags };
}

/** The ring in flat units: degrees with the longitude scaled to the latitude. Good for the cross test. */
function flat(ring: LngLat[]): Pt[] {
	const lat = ring.length ? ring[0][1] : 0;
	const k = Math.cos((lat * Math.PI) / 180);
	return ring.map((p): Pt => [p[0] * k, p[1]]);
}

/** The segments (by index) of the first two pieces that cross, or null. The ring is cleaned first. */
export function crossingSegments(points: LngLat[], segments: Segment[] = [], closing: LngLat[] = []): number[] | null {
	if (points.length < 3) return null;
	const { ring, tags } = ringOf(points, segments, closing);
	const clean = cleanRing(flat(ring), tags);
	const hit = firstCrossing(clean.ring);
	if (!hit) return null;
	return [...new Set([clean.tags[hit[0]], clean.tags[hit[1]]])].sort((a, b) => a - b);
}

/** The closed polygon of the points, or null for fewer than three points. closing: the inner points of the last edge. */
export function polygonOf(points: [number, number][], segments: Segment[] = [], closing: LngLat[] = []): PolygonGeometry | null {
	if (points.length < 3) return null;
	const { ring, tags } = ringOf(points, segments, closing);
	// Spikes (the ring turns back on itself) go away. They make the ring not valid.
	const lat = ring[0][1];
	const k = Math.cos((lat * Math.PI) / 180);
	const clean = cleanRing(ring.map((p): Pt => [p[0] * k, p[1]]), tags).ring.map((p) => [p[0] / k, p[1]]);
	return { type: 'Polygon', coordinates: [clean] };
}

/** The draft as features: the points, one line for each segment (red when it crosses) and the polygon. */
export function draftFeatures(points: [number, number][], segments: Segment[] = [], bad: readonly number[] = []): FeatureCollection {
	const features: FeatureCollection['features'] = points.map((p, i) => ({
		type: 'Feature',
		id: i,
		geometry: { type: 'Point', coordinates: p },
		properties: { kind: 'point', first: i === 0 && points.length >= 3 }
	}));
	const n = points.length;
	for (let i = 0; i < n - 1 || (n >= 3 && i === n - 1); i++) {
		const to = points[(i + 1) % n];
		const inner = i < n - 1 ? (segments[i]?.path ?? []) : [];
		features.push({ type: 'Feature', geometry: { type: 'LineString', coordinates: [points[i], ...inner, to] }, properties: { kind: 'line', seg: i, bad: bad.includes(i) } });
	}
	if (n >= 3) {
		const { ring } = ringOf(points, segments);
		features.push({ type: 'Feature', geometry: { type: 'Polygon', coordinates: [ring] }, properties: { kind: 'fill' } });
	}
	return { type: 'FeatureCollection', features };
}

/** Return the [x, y] lines of rendered features: line layers and the edges of water areas. */
export function featureLines(features: Pick<MapGeoJSONFeature, 'geometry' | 'layer' | 'sourceLayer'>[], toPx: (p: LngLat) => Pt, max = MAX_FEATURES): Pt[][] {
	const out: Pt[][] = [];
	const seen = new Set<string>();
	for (const f of features) {
		if (out.length >= max * 4) break;
		const type = f.layer?.type;
		const g = f.geometry as { type: string; coordinates: unknown };
		let parts: LngLat[][] = [];
		if (type === 'line') {
			if (g.type === 'LineString') parts = [g.coordinates as LngLat[]];
			else if (g.type === 'MultiLineString') parts = g.coordinates as LngLat[][];
			else if (g.type === 'Polygon') parts = g.coordinates as LngLat[][];
			else if (g.type === 'MultiPolygon') parts = (g.coordinates as LngLat[][][]).flat();
		} else if (type === 'fill' && f.sourceLayer === 'water') {
			if (g.type === 'Polygon') parts = g.coordinates as LngLat[][];
			else if (g.type === 'MultiPolygon') parts = (g.coordinates as LngLat[][][]).flat();
		}
		for (const part of parts) {
			if (part.length < 2) continue;
			// A style draws one road with two layers (casing and fill). Keep one copy.
			const key = `${part.length}|${part[0]}|${part[part.length - 1]}`;
			if (seen.has(key)) continue;
			seen.add(key);
			out.push(part.map(toPx));
		}
	}
	return out;
}

export interface DrawState {
	points: number;
	snap: boolean;
	/** The segments that cross another segment (indexes), and the first snapped one of them, or null. */
	crossing: { segments: number[]; straighten: number | null } | null;
	/** True when the pointer is near the first point and a click closes the shape. */
	nearFirst: boolean;
}

export interface DrawOptions {
	color: string;
	snap: boolean;
	ondone: (g: PolygonGeometry) => void;
	onchange: (s: DrawState) => void;
	/** Put an element on the map at a point (a MapLibre Marker). The map module gives it. */
	marker: (el: HTMLElement, at: LngLat) => { remove(): void };
}

export class DrawController {
	private points: LngLat[] = [];
	private segments: Segment[] = [];
	private buttons: { remove(): void }[] = [];
	private snap: boolean;
	private crossing: DrawState['crossing'] = null;
	private nearFirst = false;
	private readonly map: MapLibreMap;
	private readonly opts: DrawOptions;
	private hadDoubleClickZoom = false;

	constructor(map: MapLibreMap, opts: DrawOptions) {
		this.map = map;
		this.opts = opts;
		this.snap = opts.snap;
		this.hadDoubleClickZoom = map.doubleClickZoom.isEnabled();
		map.doubleClickZoom.disable();
		map.getCanvas().style.cursor = 'crosshair';
		this.addLayers();
		map.on('click', this.onClick);
		map.on('dblclick', this.onDblClick);
		map.on('mousemove', this.onMove);
	}

	private addLayers(): void {
		const m = this.map;
		const color = this.opts.color;
		if (!m.getSource(DRAW_SOURCE)) m.addSource(DRAW_SOURCE, { type: 'geojson', data: draftFeatures([]) as SourceData });
		if (!m.getLayer('draw-area-fill')) {
			m.addLayer({ id: 'draw-area-fill', type: 'fill', source: DRAW_SOURCE, filter: ['==', ['get', 'kind'], 'fill'], paint: { 'fill-color': color, 'fill-opacity': 0.12 } });
			m.addLayer({
				id: 'draw-area-line',
				type: 'line',
				source: DRAW_SOURCE,
				filter: ['==', ['get', 'kind'], 'line'],
				paint: {
					'line-color': ['case', ['get', 'bad'], BAD_COLOR, color],
					'line-width': ['case', ['get', 'bad'], 4, 2],
					'line-dasharray': [2, 1]
				}
			});
			m.addLayer({
				id: 'draw-area-points',
				type: 'circle',
				source: DRAW_SOURCE,
				filter: ['==', ['get', 'kind'], 'point'],
				// The first point is larger from three points. A click on it closes the polygon.
				paint: { 'circle-radius': ['case', ['get', 'first'], 7, 5], 'circle-color': '#ffffff', 'circle-stroke-color': color, 'circle-stroke-width': 2 }
			});
		}
	}

	private state(): DrawState {
		return { points: this.points.length, snap: this.snap, crossing: this.crossing, nearFirst: this.nearFirst };
	}

	/** Check the ring, draw the draft again, put the straight buttons on the snapped segments and send the state. */
	private update(): void {
		const segs = crossingSegments(this.points, this.segments);
		this.crossing = segs ? { segments: segs, straighten: segs.find((i) => this.segments[i]?.snapped) ?? null } : null;
		(this.map.getSource(DRAW_SOURCE) as GeoJSONSource | undefined)?.setData(draftFeatures(this.points, this.segments, segs ?? []) as SourceData);
		for (const b of this.buttons) b.remove();
		this.buttons = [];
		this.segments.forEach((s, i) => {
			if (!s.snapped || !s.path.length) return;
			const bad = segs?.includes(i) ?? false;
			const el = document.createElement('button');
			el.type = 'button';
			el.className = STRAIGHT_CLASS;
			el.textContent = '╱';
			el.title = 'Make this segment straight';
			el.setAttribute('aria-label', `Make segment ${i + 1} straight`);
			el.dataset.testid = 'draw-straight';
			const tint = bad ? BAD_COLOR : this.opts.color;
			el.style.cssText = `width:22px;height:22px;min-height:0;min-width:0;padding:0;border-radius:999px;font-size:12px;line-height:1;cursor:pointer;background:var(--surface,#fff);color:${tint};border:1.5px solid ${tint};box-shadow:var(--shadow,none)`;
			el.addEventListener('click', (e) => {
				e.stopPropagation();
				this.straighten(i);
			});
			this.buttons.push(this.opts.marker(el, s.path[Math.floor(s.path.length / 2)]));
		});
		this.opts.onchange(this.state());
	}

	private px(p: LngLat): Pt {
		const q = this.map.project(p);
		return [q.x, q.y];
	}

	private same = (a: LngLat, b: LngLat): boolean => {
		const pa = this.px(a);
		const pb = this.px(b);
		return Math.hypot(pa[0] - pb[0], pa[1] - pb[1]) < SAME_POINT_PX;
	};

	private nearStart(p: LngLat): boolean {
		if (this.points.length < 3) return false;
		const a = this.px(this.points[0]);
		const b = this.px(p);
		return Math.hypot(a[0] - b[0], a[1] - b[1]) < CLOSE_PX;
	}

	/** The segment from a to b: snapped to the lines of the basemap, else straight. start, end: a and b on the line. */
	private route(a: LngLat, b: LngLat): { segment: Segment; start: LngLat | null; end: LngLat | null } {
		const none = { segment: { path: [], snapped: false }, start: null, end: null };
		if (!this.snap) return none;
		try {
			const pa = this.px(a);
			const pb = this.px(b);
			const span = Math.hypot(pb[0] - pa[0], pb[1] - pa[1]);
			const pad = Math.min(200, Math.max(2 * SNAP_DEFAULTS.tolerance, span * 0.3));
			const box: [[number, number], [number, number]] = [
				[Math.min(pa[0], pb[0]) - pad, Math.min(pa[1], pb[1]) - pad],
				[Math.max(pa[0], pb[0]) + pad, Math.max(pa[1], pb[1]) + pad]
			];
			const own = new Set([DRAW_SOURCE]);
			const found = this.map
				.queryRenderedFeatures(box)
				.filter((f) => !own.has(f.source) && this.map.getSource(f.source)?.type === 'vector')
				.slice(0, MAX_FEATURES * 4);
			const lines = featureLines(found, (p) => this.px(p));
			// The budget covers the path search only. The feature query takes longer on a busy device, and a
			// slow query must not turn each segment straight.
			const start = performance.now();
			const res = snapSegment(pa, pb, lines, { ...SNAP_DEFAULTS, deadline: start + SNAP_BUDGET_MS, now: () => performance.now() });
			if (!res.snapped || !res.start || !res.end) return none;
			const ll = (p: Pt): LngLat => {
				const q = this.map.unproject(p);
				return [q.lng, q.lat];
			};
			const inner = res.path.slice(1, -1).map(ll);
			if (!inner.length) return none;
			return { segment: { path: inner, snapped: true }, start: ll(res.start), end: ll(res.end) };
		} catch {
			// A failed snap must not stop the draw. The segment is straight.
			return none;
		}
	}

	private onMove = (e: MapMouseEvent): void => {
		const near = this.nearStart([e.lngLat.lng, e.lngLat.lat]);
		// The draw mode owns the cursor. Other layers do not change it.
		this.map.getCanvas().style.cursor = near ? 'pointer' : 'crosshair';
		if (near !== this.nearFirst) {
			this.nearFirst = near;
			this.opts.onchange(this.state());
		}
	};

	private onClick = (e: MapMouseEvent): void => {
		const target = e.originalEvent?.target as Element | null;
		if (target?.closest?.(`.${STRAIGHT_CLASS}`)) return;
		let p: LngLat = [e.lngLat.lng, e.lngLat.lat];
		const n = this.points.length;
		if (this.nearStart(p)) {
			this.finish();
			return;
		}
		if (n && this.same(this.points[n - 1], p)) return;
		if (n) {
			const r = this.route(this.points[n - 1], p);
			this.segments.push(r.segment);
			// Both points move onto the line. The ring then has no jog from the line to a click and back.
			// The point before keeps its place when a snapped segment already ends there.
			if (r.start && !this.segments[n - 2]?.snapped) this.points[n - 1] = r.start;
			if (r.end) p = r.end;
		}
		this.points.push(p);
		this.update();
	};

	private onDblClick = (e: MapMouseEvent): void => {
		e.preventDefault();
		this.finish();
	};

	/** Turn snapping on or off for the next segments. */
	setSnap(on: boolean): void {
		this.snap = on;
		this.opts.onchange(this.state());
	}

	/** Remove the last point and its segment. */
	undo(): void {
		if (!this.points.length) return;
		this.points.pop();
		this.segments.length = Math.max(0, this.points.length - 1);
		this.update();
	}

	/** Make one segment straight. */
	straighten(i: number): void {
		if (!this.segments[i]) return;
		this.segments[i] = { path: [], snapped: false };
		this.update();
	}

	/** Close the polygon. Returns false when it has fewer than three points. */
	finish(): boolean {
		if (this.points.length < 3) return false;
		const last = this.points[this.points.length - 1];
		const first = this.points[0];
		// The closing segment joins the two clicked points. Its snapped start and end stay as inner points.
		const r = this.route(last, first);
		const closing = r.start && r.end ? [r.start, ...r.segment.path, r.end] : [];
		let poly = polygonOf(this.points, this.segments, closing);
		// A snapped closing segment that crosses the shape is dropped. The closing segment is then straight.
		if (closing.length && crossingSegments(this.points, this.segments, closing) && !crossingSegments(this.points, this.segments)) {
			poly = polygonOf(this.points, this.segments);
		}
		if (!poly) return false;
		const ring = capRing(poly.coordinates[0] as Pt[], MAX_AREA_POINTS);
		this.stop();
		this.opts.ondone({ type: 'Polygon', coordinates: [ring] });
		return true;
	}

	/** Remove the draft, the buttons and the listeners. */
	stop(): void {
		const m = this.map;
		m.off('click', this.onClick);
		m.off('dblclick', this.onDblClick);
		m.off('mousemove', this.onMove);
		if (this.hadDoubleClickZoom) m.doubleClickZoom.enable();
		m.getCanvas().style.cursor = '';
		for (const b of this.buttons) b.remove();
		this.buttons = [];
		for (const id of DRAW_LAYERS) if (m.getLayer(id)) m.removeLayer(id);
		if (m.getSource(DRAW_SOURCE)) m.removeSource(DRAW_SOURCE);
		this.points = [];
		this.segments = [];
	}
}
