// Optional map layers: crime, air quality and weather (work package OPT-LAYERS, PLAN.md section 13.9).
// Each layer has its own provider switch on the server. The switch is off after install.
// With the switch off, the server does not list the layer and the chip does not show.
// The layers call only the Scout API. They draw points and plain text. They draw no photo.
import type { GeoJSONSource, Map as MapLibreMap, MapLayerMouseEvent } from 'maplibre-gl';
import { api } from '../api';
import type { FeatureCollection, SourceData } from './layers';

export type OptionalKind = 'crime' | 'air' | 'weather';

export interface PopupField {
	field: string;
	label: string;
	kind?: 'date_ms' | 'datetime' | 'periods';
}

export interface OptionalStyle {
	type?: string;
	color?: string;
	color_field?: string;
	colors?: Record<string, string>;
	label_field?: string;
	popup?: PopupField[];
}

export interface OptionalLayer {
	key: string;
	kind: OptionalKind;
	name: string;
	attribution: string | null;
	note: string | null;
	style: OptionalStyle;
	feature_count: number | null;
	imported_at: string | null;
}

/** The text that the page shows for one tapped point. */
export interface OptionalInfo {
	layer: OptionalLayer;
	title: string;
	lines: { label: string; value: string }[];
}

export const CHIP_LABELS: Record<OptionalKind, string> = { crime: 'Crime', air: 'Air', weather: 'Weather' };
const KEY_RE = /^[a-z][a-z0-9_]{0,63}$/;
const COLOR_RE = /^#[0-9a-fA-F]{6}$/;
const DEFAULT_COLOR = '#6b7280';
const EMPTY_FC = { type: 'FeatureCollection', features: [] } as unknown as SourceData;
/** A layer that is on gets new data after this time. */
const REFRESH_MS = 10 * 60 * 1000;

const PREF_KEY = 'scout.optionalLayers';

/** Read the keys of the optional layers that this browser turned on. */
export function getOptionalPrefs(): string[] {
	try {
		const v: unknown = JSON.parse(localStorage.getItem(PREF_KEY) ?? '[]');
		return Array.isArray(v) ? v.filter((k): k is string => typeof k === 'string' && KEY_RE.test(k)) : [];
	} catch {
		return [];
	}
}

export function setOptionalPrefs(keys: string[]): void {
	try {
		localStorage.setItem(PREF_KEY, JSON.stringify(keys));
	} catch {
		// Private mode can refuse storage. The choice then lasts for this page only.
	}
}

export function sourceId(key: string): string {
	return `optional-${key}`;
}

export function isOptionalSource(id: string | undefined): boolean {
	return !!id && id.startsWith('optional-');
}

/** Read the layers that are on. Each error gives an empty list, so a failed request shows no chip. */
export async function loadOptionalLayers(signal?: AbortSignal): Promise<OptionalLayer[]> {
	try {
		const r = await api<{ layers: OptionalLayer[] }>('/api/optional-layers', { signal });
		const list = Array.isArray(r?.layers) ? r.layers : [];
		return list.filter((l) => l && KEY_RE.test(l.key) && l.kind in CHIP_LABELS && typeof l.style === 'object');
	} catch {
		return [];
	}
}

function safeColor(v: unknown): string {
	return typeof v === 'string' && COLOR_RE.test(v) ? v : DEFAULT_COLOR;
}

/** Return the MapLibre color expression of a layer: a color for each value of color_field, or one color. */
export function colorExpression(style: OptionalStyle): unknown {
	const field = style.color_field;
	const entries = Object.entries(style.colors ?? {}).filter(([, c]) => typeof c === 'string' && COLOR_RE.test(c));
	if (typeof field !== 'string' || !KEY_RE.test(field.toLowerCase()) || entries.length === 0) {
		return safeColor(style.color);
	}
	return ['match', ['to-string', ['get', field]], ...entries.flat(), DEFAULT_COLOR];
}

function text(v: unknown): string {
	if (typeof v === 'string') return v.trim();
	if (typeof v === 'number' && Number.isFinite(v)) return String(v);
	return '';
}

function dateText(v: unknown, withTime: boolean): string {
	const d = typeof v === 'number' ? new Date(v) : typeof v === 'string' && v ? new Date(v) : null;
	if (!d || Number.isNaN(d.getTime())) return '';
	return withTime
		? d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })
		: d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
}

interface Period {
	name?: unknown;
	temperature?: unknown;
	unit?: unknown;
	short?: unknown;
	precipitation?: unknown;
}

/** MapLibre gives a list or an object property of a rendered feature as JSON text. */
function parsed(v: unknown): unknown {
	if (typeof v !== 'string') return v;
	try {
		return JSON.parse(v);
	} catch {
		return null;
	}
}

function periodLines(v: unknown): { label: string; value: string }[] {
	const list = parsed(v);
	if (!Array.isArray(list)) return [];
	return (list as Period[]).slice(0, 6).flatMap((p) => {
		const name = text(p?.name);
		const temp = text(p?.temperature);
		if (!name || !temp) return [];
		const rain = typeof p.precipitation === 'number' && p.precipitation > 0 ? `, ${p.precipitation}% rain` : '';
		const value = [`${temp}°${text(p.unit) || 'F'}`, text(p.short)].filter(Boolean).join(' ') + rain;
		return [{ label: name, value }];
	});
}

/** Return the title and the text lines of one feature. The layer style names the fields. */
export function describeFeature(layer: OptionalLayer, props: Record<string, unknown>): OptionalInfo {
	const lines: { label: string; value: string }[] = [];
	for (const f of layer.style.popup ?? []) {
		if (!f || typeof f.field !== 'string' || typeof f.label !== 'string') continue;
		const raw = props[f.field];
		if (f.kind === 'periods') {
			lines.push(...periodLines(raw));
			continue;
		}
		const value = f.kind === 'date_ms' ? dateText(raw, false) : f.kind === 'datetime' ? dateText(raw, true) : text(raw);
		if (value) lines.push({ label: f.label.slice(0, 40), value: value.slice(0, 200) });
	}
	return { layer, title: text(props.name) || layer.name, lines };
}

export type OptionalListener = (info: OptionalInfo | null) => void;

/** Controls the sources and layers of the optional layers of one map. A new map gets a new controller. */
export class OptionalLayers {
	private layers: OptionalLayer[] = [];
	private on = new Set<string>();
	private loadedAt = new Map<string, number>();
	private ctrl = new Map<string, AbortController>();
	private handlers = new Map<string, (e: MapLayerMouseEvent) => void>();
	private timer: ReturnType<typeof setInterval> | null = null;
	private destroyed = false;
	private waiting = false;

	constructor(
		private map: MapLibreMap,
		private listener: OptionalListener
	) {
		map.on('style.load', this.install);
		this.timer = setInterval(() => this.refreshAll(), 60 * 1000);
	}

	/** Set the known layers and the keys of the layers that are on. */
	set(layers: OptionalLayer[], on: string[]): void {
		this.layers = layers;
		this.on = new Set(on.filter((k) => layers.some((l) => l.key === k)));
		this.install();
	}

	/** The point layer ids of the layers that are on. The hover card picks from them. */
	pointLayers(): string[] {
		return this.layers.filter((l) => this.on.has(l.key)).map((l) => `${sourceId(l.key)}-points`);
	}

	/** The hover card text of one point of a point layer, or null for another layer. */
	peek(layerId: string, props: Record<string, unknown>): { title: string; lines: string[] } | null {
		const layer = this.layers.find((l) => `${sourceId(l.key)}-points` === layerId);
		if (!layer) return null;
		const info = describeFeature(layer, props);
		return { title: info.title, lines: info.lines.slice(0, 3).map((l) => `${l.label}: ${l.value}`) };
	}

	destroy(): void {
		this.destroyed = true;
		if (this.timer) clearInterval(this.timer);
		for (const c of this.ctrl.values()) c.abort();
		this.map.off('style.load', this.install);
		for (const [id, fn] of this.handlers) this.map.off('click', id, fn);
	}

	/** Add the source and the layers of each known layer. setStyle removes them, so this runs after each style load. */
	private install = (): void => {
		const m = this.map;
		if (this.destroyed) return;
		if (!m.isStyleLoaded()) {
			// The style or a source still loads. MapLibre refuses a new source now. Try again when the map is idle.
			if (!this.waiting) {
				this.waiting = true;
				m.once('idle', () => {
					this.waiting = false;
					this.install();
				});
			}
			return;
		}
		for (const layer of this.layers) {
			const src = sourceId(layer.key);
			const circle = `${src}-points`;
			const label = `${src}-labels`;
			const visibility = this.on.has(layer.key) ? 'visible' : 'none';
			if (!m.getSource(src)) {
				m.addSource(src, { type: 'geojson', data: EMPTY_FC });
				this.loadedAt.delete(layer.key);
			}
			if (!m.getLayer(circle)) {
				// Put the points under the listing layers, so a listing pin stays on top.
				const before = ['campgrounds-points', 'listings-dots'].find((id) => m.getLayer(id));
				m.addLayer(
					{
						id: circle,
						type: 'circle',
						source: src,
						layout: { visibility },
						paint: {
							'circle-color': colorExpression(layer.style) as string,
							'circle-radius': ['interpolate', ['linear'], ['zoom'], 8, layer.kind === 'crime' ? 3 : 8, 15, 10],
							'circle-opacity': layer.kind === 'crime' ? 0.75 : 0.9,
							'circle-stroke-color': '#ffffff',
							'circle-stroke-width': 1
						}
					},
					before
				);
			}
			const labelField = layer.style.label_field;
			if (typeof labelField === 'string' && KEY_RE.test(labelField) && !m.getLayer(label)) {
				m.addLayer({
					id: label,
					type: 'symbol',
					source: src,
					layout: {
						visibility,
						'text-field': ['to-string', ['get', labelField]],
						'text-size': 12,
						'text-offset': [0, 1.4],
						'text-allow-overlap': true
					},
					paint: { 'text-color': '#1b1b1b', 'text-halo-color': '#ffffff', 'text-halo-width': 1.5 }
				});
			}
			for (const id of [circle, label]) {
				if (m.getLayer(id)) m.setLayoutProperty(id, 'visibility', visibility);
			}
			if (!this.handlers.has(circle)) {
				const fn = (e: MapLayerMouseEvent) => {
					const hit = e.features?.[0];
					if (hit) this.listener(describeFeature(layer, (hit.properties ?? {}) as Record<string, unknown>));
				};
				this.handlers.set(circle, fn);
				m.on('click', circle, fn);
			}
			if (this.on.has(layer.key)) void this.refresh(layer);
		}
	};

	private refreshAll(): void {
		for (const layer of this.layers) {
			if (this.on.has(layer.key)) void this.refresh(layer);
		}
	}

	private async refresh(layer: OptionalLayer): Promise<void> {
		const loaded = this.loadedAt.get(layer.key);
		if (loaded !== undefined && Date.now() - loaded < REFRESH_MS) return;
		const source = this.map.getSource(sourceId(layer.key)) as GeoJSONSource | undefined;
		if (!source || this.destroyed) return;
		this.ctrl.get(layer.key)?.abort();
		const ctrl = new AbortController();
		this.ctrl.set(layer.key, ctrl);
		this.loadedAt.set(layer.key, Date.now());
		try {
			const fc = await api<FeatureCollection>(`/api/optional-layers/${layer.key}/features.geojson`, {
				signal: ctrl.signal
			});
			if (ctrl.signal.aborted || this.destroyed) return;
			source.setData(fc as SourceData);
		} catch {
			if (ctrl.signal.aborted || this.destroyed) return;
			// The layer is off on the server now, or the request failed. Show no point. Try again later.
			source.setData(EMPTY_FC);
			this.loadedAt.delete(layer.key);
		}
	}
}
