// "Plan notes" map layer (PLAN.md section 9.3 group Notes, subsystem-shared-chat.md 7.4).
// One pin for each active note with a point or a link (GET /api/plan/notes.geojson).
// Notes on the same area share the area label point. The source clusters them, and the count shows.
// A pin carries plain text only. No layer draws a photo or loads a URL from a note.
import type { GeoJSONSource, Map as MapLibreMap, MapGeoJSONFeature } from 'maplibre-gl';
import type { PinProps } from '../../plan/types';

export const PLAN_NOTES = 'plan-notes';
export const PLAN_NOTE_LAYERS = ['plan-notes-clusters', 'plan-notes-count', 'plan-notes-points'];
export const PLAN_NOTE_CLICK_LAYERS = ['plan-notes-clusters', 'plan-notes-points'];
export const PLAN_NOTES_URL = '/api/plan/notes.geojson';

/** The zoom where the source stops clustering. Pins on one point stay one cluster at each zoom. */
const CLUSTER_MAX_ZOOM = 16;

export interface PlanNoteColors {
	pin: string;
	likes: string;
	dislikes: string;
	halo: string;
	text: string;
}

export function readPlanNoteColors(): PlanNoteColors {
	const css = getComputedStyle(document.documentElement);
	const v = (name: string, fallback: string) => css.getPropertyValue(name).trim() || fallback;
	return {
		pin: v('--plan-note', '#6d4bb8'),
		likes: v('--plan-note-likes', '#1f7a3a'),
		dislikes: v('--plan-note-dislikes', '#b3261e'),
		halo: v('--surface', '#ffffff'),
		text: '#ffffff'
	};
}

/** Add the source and the layers. Call this after each style load, because setStyle removes them. */
export function addPlanNotesLayer(map: MapLibreMap, data: unknown, visible: boolean, colors: PlanNoteColors): void {
	if (!map.getSource(PLAN_NOTES)) {
		map.addSource(PLAN_NOTES, {
			type: 'geojson',
			data: data as Parameters<GeoJSONSource['setData']>[0],
			cluster: true,
			clusterRadius: 28,
			clusterMaxZoom: CLUSTER_MAX_ZOOM
		});
	}
	const visibility = (visible ? 'visible' : 'none') as 'visible' | 'none';
	if (map.getLayer('plan-notes-clusters')) return;
	map.addLayer({
		id: 'plan-notes-clusters',
		type: 'circle',
		source: PLAN_NOTES,
		filter: ['has', 'point_count'],
		layout: { visibility },
		paint: {
			'circle-color': colors.pin,
			'circle-radius': ['step', ['get', 'point_count'], 12, 5, 15, 20, 19],
			'circle-stroke-color': colors.halo,
			'circle-stroke-width': 2
		}
	});
	map.addLayer({
		id: 'plan-notes-count',
		type: 'symbol',
		source: PLAN_NOTES,
		filter: ['has', 'point_count'],
		layout: {
			visibility,
			'text-field': ['get', 'point_count_abbreviated'],
			'text-font': ['Noto Sans Regular'],
			'text-size': 12,
			'text-allow-overlap': true
		},
		paint: { 'text-color': colors.text }
	});
	map.addLayer({
		id: 'plan-notes-points',
		type: 'circle',
		source: PLAN_NOTES,
		filter: ['!', ['has', 'point_count']],
		layout: { visibility },
		paint: {
			'circle-color': [
				'match',
				['get', 'stance'],
				'likes',
				colors.likes,
				'dislikes',
				colors.dislikes,
				colors.pin
			],
			'circle-radius': ['interpolate', ['linear'], ['zoom'], 8, 6, 15, 9],
			'circle-stroke-color': colors.pin,
			'circle-stroke-width': 3
		}
	});
}

export function setPlanNotesData(map: MapLibreMap, data: unknown): void {
	(map.getSource(PLAN_NOTES) as GeoJSONSource | undefined)?.setData(data as Parameters<GeoJSONSource['setData']>[0]);
}

function pinProps(p: Record<string, unknown> | null | undefined): PinProps | null {
	if (!p || typeof p.note_id !== 'number') return null;
	return p as unknown as PinProps;
}

/**
 * Return the notes of a clicked pin or cluster.
 * A cluster that can open into more pins returns a zoom. A cluster at its last zoom returns its notes.
 */
export async function notesAt(
	map: MapLibreMap,
	hit: MapGeoJSONFeature
): Promise<{ zoom: number; center: [number, number] } | { notes: PinProps[] }> {
	if (hit.layer.id === 'plan-notes-points') {
		const one = pinProps(hit.properties);
		return { notes: one ? [one] : [] };
	}
	const source = map.getSource(PLAN_NOTES) as GeoJSONSource;
	const clusterId = hit.properties.cluster_id as number;
	const center = (hit.geometry as unknown as { coordinates: [number, number] }).coordinates;
	const zoom = await source.getClusterExpansionZoom(clusterId);
	if (zoom <= CLUSTER_MAX_ZOOM && zoom > map.getZoom() + 0.01) return { zoom, center };
	const leaves = await source.getClusterLeaves(clusterId, 50, 0);
	const notes = leaves.map((f) => pinProps(f.properties)).filter((x): x is PinProps => x !== null);
	notes.sort((a, b) => (a.date < b.date ? 1 : a.date > b.date ? -1 : b.note_id - a.note_id));
	return { notes };
}
