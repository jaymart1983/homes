// Price heat layer (work package OPT-HEAT, PLAN.md section 12.4 table). Optional part.
// The server setting optional.price_heat turns it on. With the setting off, the chip does not show.
// The server puts the in-band listings of the view in square cells. The map colors each cell by t (0 to 1).
// The layer draws no photo and calls only the Scout API.
import type { GeoJSONSource, Map as MapLibreMap } from 'maplibre-gl';
import { api, ApiError, errorText } from '../api';
import type { FeatureCollection, SourceData } from './layers';

export const HEAT = 'price-heat';
export const HEAT_LAYERS = ['price-heat-fill'];
const FETCH_WAIT_MS = 300;

export type HeatMeasure = 'price' | 'ppsf';

export interface HeatLegend {
	measure: HeatMeasure;
	label: string;
	unit: string;
	low: number;
	high: number;
	cell_m: number;
	min_count: number;
}

export interface HeatConfig {
	enabled: boolean;
	measures: { key: HeatMeasure; label: string }[];
	min_count: number;
}

export type HeatCollection = FeatureCollection & { legend?: HeatLegend };

export const HEAT_OFF: HeatConfig = { enabled: false, measures: [], min_count: 3 };

/** Read the switch. Each error gives "off", so a failed request never shows the chip. */
export async function loadHeatConfig(signal?: AbortSignal): Promise<HeatConfig> {
	try {
		const c = await api<HeatConfig>('/api/heat/config', { signal });
		return c && c.enabled === true ? c : HEAT_OFF;
	} catch {
		return HEAT_OFF;
	}
}

export interface HeatColors {
	low: string;
	mid: string;
	high: string;
}

/** Cool color for a low median, hot color for a high median. Tokens can replace the defaults. */
export function readHeatColors(): HeatColors {
	const css = getComputedStyle(document.documentElement);
	const v = (name: string, fallback: string) => css.getPropertyValue(name).trim() || fallback;
	return { low: v('--heat-low', '#2c7bb6'), mid: v('--heat-mid', '#ffd166'), high: v('--heat-high', '#d7191c') };
}

/** Return the view as west,south,east,north with 5 decimals, inside the valid range. */
export function bboxParam(b: { west: number; south: number; east: number; north: number }): string {
	const clamp = (x: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, x));
	const r = (x: number) => x.toFixed(5);
	return [
		r(clamp(b.west, -180, 180)),
		r(clamp(b.south, -90, 90)),
		r(clamp(b.east, -180, 180)),
		r(clamp(b.north, -90, 90))
	].join(',');
}

export function heatUrl(bbox: string, zoom: number, measure: HeatMeasure): string {
	const q = new URLSearchParams({ bbox, zoom: zoom.toFixed(2), measure });
	return `/api/heat.geojson?${q.toString()}`;
}

export type HeatListener = (legend: HeatLegend | null, error: string | null) => void;

/** Controls the heat source and layer of one map. A new map gets a new controller. */
export class PriceHeat {
	private measure: HeatMeasure | null = null;
	private ctrl: AbortController | null = null;
	private timer: ReturnType<typeof setTimeout> | null = null;
	private destroyed = false;

	constructor(
		private map: MapLibreMap,
		private listener: HeatListener
	) {
		map.on('style.load', this.install);
		map.on('moveend', this.schedule);
	}

	setMeasure(measure: HeatMeasure | null): void {
		if (measure === this.measure) return;
		this.measure = measure;
		this.applyVisibility();
		if (measure === null) {
			this.abort();
			this.listener(null, null);
			return;
		}
		void this.refresh();
	}

	destroy(): void {
		this.destroyed = true;
		this.abort();
		if (this.timer) clearTimeout(this.timer);
		this.map.off('style.load', this.install);
		this.map.off('moveend', this.schedule);
	}

	/** Add the source and the layer. setStyle removes them, so this runs after each style load. */
	private install = (): void => {
		const m = this.map;
		const colors = readHeatColors();
		if (!m.getSource(HEAT)) {
			m.addSource(HEAT, { type: 'geojson', data: { type: 'FeatureCollection', features: [] } as SourceData });
		}
		if (!m.getLayer('price-heat-fill')) {
			// Put the cells under the point layers, so the pins stay on top.
			const before = ['campgrounds-points', 'listings-clusters'].find((id) => m.getLayer(id));
			m.addLayer(
				{
					id: 'price-heat-fill',
					type: 'fill',
					source: HEAT,
					layout: { visibility: this.measure ? 'visible' : 'none' },
					paint: {
						'fill-color': ['interpolate', ['linear'], ['get', 't'], 0, colors.low, 0.5, colors.mid, 1, colors.high],
						'fill-opacity': ['interpolate', ['linear'], ['zoom'], 8, 0.5, 15, 0.35],
						'fill-outline-color': 'rgba(0,0,0,0)'
					}
				},
				before
			);
		}
		void this.refresh();
	};

	private schedule = (): void => {
		if (!this.measure) return;
		if (this.timer) clearTimeout(this.timer);
		this.timer = setTimeout(() => void this.refresh(), FETCH_WAIT_MS);
	};

	private applyVisibility(): void {
		if (this.map.getLayer('price-heat-fill')) {
			this.map.setLayoutProperty('price-heat-fill', 'visibility', this.measure ? 'visible' : 'none');
		}
	}

	private abort(): void {
		this.ctrl?.abort();
		this.ctrl = null;
	}

	private async refresh(): Promise<void> {
		const measure = this.measure;
		const source = this.map.getSource(HEAT) as GeoJSONSource | undefined;
		if (!measure || !source || this.destroyed) return;
		this.abort();
		const ctrl = new AbortController();
		this.ctrl = ctrl;
		const b = this.map.getBounds();
		const url = heatUrl(
			bboxParam({ west: b.getWest(), south: b.getSouth(), east: b.getEast(), north: b.getNorth() }),
			this.map.getZoom(),
			measure
		);
		try {
			const fc = await api<HeatCollection>(url, { signal: ctrl.signal });
			if (ctrl.signal.aborted || this.destroyed) return;
			source.setData(fc as SourceData);
			this.listener(fc.legend ?? null, null);
		} catch (err) {
			if (ctrl.signal.aborted || this.destroyed) return;
			source.setData({ type: 'FeatureCollection', features: [] } as SourceData);
			const text = err instanceof ApiError && err.status === 404 ? 'The price heat layer is off.' : errorText(err);
			this.listener(null, text);
		}
	}
}
