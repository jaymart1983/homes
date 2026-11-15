<!--
	Map view (PLAN.md section 9). MapLibre GL JS with:
	- basemap choice at start (OpenFreeMap, then the local PMTiles file, then no basemap),
	- a change to the local file when the primary tile host fails during use,
	- a new map after a lost WebGL context (phones drop the context in the background),
	- the listing and campground overlays (lib/map/layers.ts). No layer draws a photo.
-->
<script lang="ts">
	import * as maplibregl from 'maplibre-gl';
	import type { GeoJSONSource, MapLayerMouseEvent, StyleSpecification } from 'maplibre-gl';
	import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?url';
	import 'maplibre-gl/dist/maplibre-gl.css';
	import { onDestroy, onMount } from 'svelte';
	import type { BasemapPref } from '../prefs';
	import { chooseBasemap, localBasemap, type Basemap, type BasemapKind } from './basemap';
	import {
		CONTEXT_RESTORE_WAIT_MS,
		EXTRACT_BOUNDS,
		FAILOVER_ERRORS,
		FAILOVER_WINDOW_MS,
		OPENFREEMAP_HOST,
		REGIONS
	} from './config';
	import { emptyStyle, fallbackStyle } from './fallback-style';
	import {
		addOverlays,
		CAMPGROUND_LAYERS,
		CAMPGROUNDS,
		CLICK_LAYERS,
		LISTING_LAYERS,
		LISTINGS,
		readColors,
		setGroupVisible,
		type FeatureCollection,
		type SourceData
	} from './layers';
	import { HEAT, PriceHeat, type HeatListener, type HeatMeasure } from './heat';
	import { isOptionalSource, OptionalLayers, type OptionalLayer, type OptionalListener } from './optional';
	import { areaReportOverlay } from './areaReportOverlay.svelte';
	import { addAreaReportLayers, AREA_REPORT, readAreaReportColors, setAreaReportData } from './layers/areaReport';
	import { addClusterLayers, AMENITY_CLUSTER_CLICK_LAYERS, AMENITY_CLUSTER_LAYERS, AMENITY_CLUSTERS, setClusterColor, setClusterData } from './layers/clusters';
	import { addEventLayers, EVENT_CLICK_LAYERS, EVENT_LAYERS, EVENTS, readEventColors, setEventData } from './layers/events';
	import { CLUSTER_MAX_ZOOM, stackIds } from './layers/listings';
	import { addPlaceLayers, PLACE_CLICK_LAYERS, PLACES, readPlaceColors, setPlaceData } from './layers/places';
	import {
		addPlanNotesLayer,
		notesAt,
		PLAN_NOTE_CLICK_LAYERS,
		PLAN_NOTE_LAYERS,
		PLAN_NOTES,
		readPlanNoteColors,
		setPlanNotesData
	} from './layers/planNotes';
	import { registerProtocols } from './protocols';
	import type { CameraRequest, Selection } from './types';

	interface Props {
		listings: FeatureCollection;
		campgrounds: FeatureCollection;
		/** UI-02: the places of the categories that are on, and the event pins of the date window. */
		places: FeatureCollection;
		events: FeatureCollection;
		eventsOn: boolean;
		/** AI-11b: the amenity cluster polygons of the active rule, and the rule color. */
		clusters: FeatureCollection;
		clustersOn: boolean;
		clusterColor: string;
		visible: { listings: boolean; campgrounds: boolean; planNotes?: boolean };
		/** CH-9: the "Plan notes" layer data (GeoJSON from /api/plan/notes.geojson). */
		planNotes?: unknown;
		flavor: 'light' | 'dark';
		basemapPref: BasemapPref;
		camera: CameraRequest | null;
		onselect: (s: Selection | null) => void;
		onbasemap: (kind: BasemapKind, notice: string | null) => void;
		/** OPT-HEAT: the measure of the optional price heat layer. Null hides the layer. */
		heat?: HeatMeasure | null;
		onheat?: HeatListener;
		/** OPT-LAYERS: the optional layers that the server lists, and the keys of the layers that are on. */
		optional?: OptionalLayer[];
		optionalOn?: string[];
		onoptional?: OptionalListener;
	}

	let {
		listings,
		campgrounds,
		places,
		events,
		eventsOn,
		clusters,
		clustersOn,
		clusterColor,
		visible,
		planNotes = null,
		flavor,
		basemapPref,
		camera,
		onselect,
		onbasemap,
		heat = null,
		onheat,
		optional = [],
		optionalOn = [],
		onoptional
	}: Props = $props();
	let heatCtl: PriceHeat | null = null;
	let optionalCtl: OptionalLayers | null = null;

	/** Each layer that takes a tap, top layer first: plan notes, listings, events, places, then cluster polygons. */
	const TAP_LAYERS = [
		...PLAN_NOTE_CLICK_LAYERS,
		...CLICK_LAYERS,
		...EVENT_CLICK_LAYERS,
		...PLACE_CLICK_LAYERS,
		...AMENITY_CLUSTER_CLICK_LAYERS
	];

	let container: HTMLDivElement;
	let map: maplibregl.Map | null = null;
	let basemap: Basemap | null = null;
	let destroyed = false;
	let restoreTimer: ReturnType<typeof setTimeout> | null = null;
	let primaryErrors: number[] = [];
	let failingOver = false;
	const stats = { rebuilds: 0, failovers: 0, contextLosses: 0 };

	const EMPTY_FC = { type: 'FeatureCollection', features: [] };

	maplibregl.setWorkerUrl(workerUrl);

	function exposeDebug(): void {
		// Read-only handle for the browser tests and for checks on a phone. It holds no secret.
		(window as unknown as { __scoutMap?: unknown }).__scoutMap = {
			get map() {
				return map;
			},
			get kind() {
				return basemap?.kind ?? null;
			},
			stats
		};
	}

	function setBasemap(b: Basemap): void {
		basemap = b;
		onbasemap(b.kind, b.notice);
	}

	function overlayData() {
		return { listings, campgrounds };
	}

	function create(style: StyleSpecification, view: { center: [number, number]; zoom: number; bearing: number; pitch: number }) {
		const m = new maplibregl.Map({
			container,
			style,
			center: view.center,
			zoom: view.zoom,
			bearing: view.bearing,
			pitch: view.pitch,
			maxBounds: [
				[EXTRACT_BOUNDS[0][0] - 4, EXTRACT_BOUNDS[0][1] - 3],
				[EXTRACT_BOUNDS[1][0] + 4, EXTRACT_BOUNDS[1][1] + 3]
			],
			attributionControl: { compact: true },
			dragRotate: false,
			pitchWithRotate: false
		});
		m.touchZoomRotate.disableRotation();
		m.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'top-right');
		m.on('style.load', () => {
			// The cluster polygons come first, then the place and event layers. The listing layers draw above them.
			// The Plan notes layer draws on top.
			addClusterLayers(m, clusters, clustersOn, clusterColor);
			addPlaceLayers(m, places, readPlaceColors());
			addEventLayers(m, events, eventsOn, readEventColors());
			// AI-8b: the parcel polygon and the report items of the open listing. They draw below the listing pins.
			addAreaReportLayers(m, areaReportOverlay.data, readAreaReportColors());
			addOverlays(m, overlayData(), visible, readColors());
			addPlanNotesLayer(m, planNotes ?? EMPTY_FC, !!visible.planNotes, readPlanNoteColors());
		});
		m.on('error', onMapError);
		m.on('webglcontextlost', onContextLost);
		m.on('webglcontextrestored', onContextRestored);
		m.on('click', onClick);
		for (const id of TAP_LAYERS) {
			m.on('mouseenter', id, () => (m.getCanvas().style.cursor = 'pointer'));
			m.on('mouseleave', id, () => (m.getCanvas().style.cursor = ''));
		}
		map = m;
		heatCtl?.destroy();
		heatCtl = new PriceHeat(m, (legend, error) => onheat?.(legend, error));
		heatCtl.setMeasure(heat);
		optionalCtl?.destroy();
		optionalCtl = new OptionalLayers(m, (info) => onoptional?.(info));
		optionalCtl.set(optional, optionalOn);
		exposeDebug();
	}

	function currentView() {
		if (!map) {
			// A camera request before the first map (for example a deep link) sets the start view.
			const r = REGIONS[0];
			if (camera?.center) return { center: camera.center, zoom: camera.zoom ?? r.zoom, bearing: 0, pitch: 0 };
			return { center: r.center, zoom: r.zoom, bearing: 0, pitch: 0 };
		}
		const c = map.getCenter();
		return { center: [c.lng, c.lat] as [number, number], zoom: map.getZoom(), bearing: map.getBearing(), pitch: map.getPitch() };
	}

	/** Remove the map and make a new one with the same view and style. */
	function rebuild(): void {
		if (destroyed || !basemap) return;
		if (restoreTimer) clearTimeout(restoreTimer);
		restoreTimer = null;
		const view = currentView();
		try {
			map?.remove();
		} catch {
			// The old map can fail to clean up after a lost context. The new map does not use it.
		}
		map = null;
		stats.rebuilds++;
		create(basemap.style, view);
	}

	function onContextLost(): void {
		stats.contextLosses++;
		if (restoreTimer) clearTimeout(restoreTimer);
		// Some browsers never restore the context. Make a new map after a short wait.
		restoreTimer = setTimeout(rebuild, CONTEXT_RESTORE_WAIT_MS);
	}

	function onContextRestored(): void {
		// MapLibre can continue after a restore, but tile buffers can be stale. A new map is safe.
		rebuild();
	}

	function contextLost(): boolean {
		const canvas = map?.getCanvas();
		const gl = canvas?.getContext('webgl2') ?? canvas?.getContext('webgl');
		return !!gl && gl.isContextLost();
	}

	function onVisibility(): void {
		if (document.visibilityState === 'visible' && map && contextLost() && !restoreTimer) rebuild();
	}

	function isPrimaryError(e: { error?: { url?: string; message?: string }; sourceId?: string }): boolean {
		if (basemap?.kind !== 'openfreemap') return false;
		const url = e.error?.url ?? '';
		if (url.includes(OPENFREEMAP_HOST)) return true;
		const id = e.sourceId;
		return (
			!!id &&
			id !== LISTINGS &&
			id !== CAMPGROUNDS &&
			id !== PLAN_NOTES &&
			id !== HEAT &&
			!isOptionalSource(id) &&
			id !== PLACES &&
			id !== EVENTS &&
			id !== AMENITY_CLUSTERS &&
			id !== AREA_REPORT
		);
	}

	async function onMapError(e: { error?: { url?: string; message?: string }; sourceId?: string }) {
		if (!isPrimaryError(e) || failingOver) return;
		const now = Date.now();
		primaryErrors = [...primaryErrors.filter((t) => now - t < FAILOVER_WINDOW_MS), now];
		if (primaryErrors.length < FAILOVER_ERRORS) return;
		failingOver = true;
		try {
			const local = await localBasemap(location.origin, flavor);
			if (local && !destroyed) {
				local.notice = 'OpenFreeMap stopped answering. The map changed to the local basemap file.';
				setBasemap(local);
				stats.failovers++;
				map?.setStyle(local.style, { diff: false });
			}
		} finally {
			primaryErrors = [];
			failingOver = false;
		}
	}

	async function onClick(e: MapLayerMouseEvent) {
		const m = map;
		if (!m) return;
		const layers = TAP_LAYERS.filter((id) => m.getLayer(id));
		// A tap target of 44 pixels: query a box around the point, not only the point.
		const r = 10;
		const hits = m.queryRenderedFeatures(
			[
				[e.point.x - r, e.point.y - r],
				[e.point.x + r, e.point.y + r]
			],
			{ layers }
		);
		// TAP_LAYERS lists the top layer first. Take the hit of the first layer that has one.
		const hit = layers.map((id) => hits.find((h) => h.layer.id === id)).find((h) => h);
		if (!hit) {
			onselect(null);
			return;
		}
		if (PLAN_NOTE_CLICK_LAYERS.includes(hit.layer.id)) {
			const found = await notesAt(m, hit);
			if ('zoom' in found) m.easeTo({ center: found.center, zoom: found.zoom });
			else onselect({ kind: 'plan_notes', notes: found.notes });
			return;
		}
		if (hit.layer.id === 'listings-clusters') {
			const source = m.getSource(LISTINGS) as GeoJSONSource;
			const zoom = await source.getClusterExpansionZoom(hit.properties.cluster_id as number);
			const geom = hit.geometry as unknown as { coordinates: [number, number] };
			m.easeTo({ center: geom.coordinates, zoom: Math.min(zoom, CLUSTER_MAX_ZOOM + 1) });
			return;
		}
		if (hit.layer.id === 'listings-stacks') {
			const key = String(hit.properties.stack_key);
			onselect({ kind: 'stack', key, ids: stackIds(listings, key) });
			return;
		}
		if (hit.layer.id === 'listings-points') {
			onselect({ kind: 'listing', id: Number(hit.id ?? hit.properties.id) });
			return;
		}
		if (hit.layer.id === 'places-clusters') {
			const source = m.getSource(PLACES) as GeoJSONSource;
			const zoom = await source.getClusterExpansionZoom(hit.properties.cluster_id as number);
			const geom = hit.geometry as unknown as { coordinates: [number, number] };
			m.easeTo({ center: geom.coordinates, zoom });
			return;
		}
		if (hit.layer.id === 'events-points') {
			// Many series can share one venue point. Take each event pin under the finger.
			const pins = hits
				.filter((h) => h.layer.id === 'events-points')
				.map((h) => ({ ...h.properties, id: Number(h.id ?? h.properties.id) }))
				.filter((p, i, all) => all.findIndex((q) => q.id === p.id) === i);
			onselect({ kind: 'events', pins });
			return;
		}
		if (hit.layer.id === 'amenity-clusters-fill') {
			onselect({ kind: 'cluster', id: String(hit.id ?? hit.properties.id) });
			return;
		}
		// A daily life place, a park or a campground: the place card. CH-9: the card shows the Plan notes of the place.
		const geom = hit.geometry as unknown as { type: string; coordinates: [number, number] };
		onselect({
			kind: 'place',
			id: Number(hit.id ?? hit.properties.id),
			properties: { ...hit.properties },
			point: geom.type === 'Point' ? [geom.coordinates[0], geom.coordinates[1]] : null
		});
	}

	onMount(() => {
		registerProtocols();
		exposeDebug();
		document.addEventListener('visibilitychange', onVisibility);
		(async () => {
			const chosen = await chooseBasemap(basemapPref, location.origin, flavor);
			if (destroyed) return;
			setBasemap(chosen);
			create(chosen.style, currentView());
		})();
	});

	onDestroy(() => {
		heatCtl?.destroy();
		heatCtl = null;
		optionalCtl?.destroy();
		optionalCtl = null;
		destroyed = true;
		if (restoreTimer) clearTimeout(restoreTimer);
		document.removeEventListener('visibilitychange', onVisibility);
		map?.remove();
		map = null;
	});

	// New data from the API.
	$effect(() => {
		const data = { listings, campgrounds };
		const m = map;
		if (!m) return;
		(m.getSource(LISTINGS) as GeoJSONSource | undefined)?.setData(data.listings as SourceData);
		(m.getSource(CAMPGROUNDS) as GeoJSONSource | undefined)?.setData(data.campgrounds as SourceData);
	});

	// OPT-HEAT: price heat layer on or off.
	$effect(() => {
		const h = heat;
		heatCtl?.setMeasure(h);
	});

	// OPT-LAYERS: optional layers on or off.
	$effect(() => {
		const list = optional;
		const on = optionalOn;
		optionalCtl?.set(list, on);
	});

	// UI-02: new place and event data, and the event layer chip.
	$effect(() => {
		const p = places;
		if (map) setPlaceData(map, p);
	});
	$effect(() => {
		const ev = events;
		if (map) setEventData(map, ev);
	});
	$effect(() => {
		const on = eventsOn;
		if (map) setGroupVisible(map, EVENT_LAYERS, on);
	});

	// AI-11b: new cluster polygons, the rule color and the cluster switch.
	$effect(() => {
		const c = clusters;
		if (map) setClusterData(map, c);
	});
	$effect(() => {
		const color = clusterColor;
		if (map) setClusterColor(map, color);
	});
	$effect(() => {
		const on = clustersOn;
		if (map) setGroupVisible(map, AMENITY_CLUSTER_LAYERS, on);
	});

	// AI-8b: the area report features of the open listing panel.
	$effect(() => {
		const data = areaReportOverlay.data;
		if (map) setAreaReportData(map, data);
	});

	// Plan notes data (CH-9).
	$effect(() => {
		const data = planNotes;
		if (map && data) setPlanNotesData(map, data);
	});

	// Layer chips.
	$effect(() => {
		const v = { ...visible };
		if (!map) return;
		setGroupVisible(map, LISTING_LAYERS, v.listings);
		setGroupVisible(map, CAMPGROUND_LAYERS, v.campgrounds);
		setGroupVisible(map, PLAN_NOTE_LAYERS, !!v.planNotes);
	});

	// Region switch, search result and a listing from a link.
	$effect(() => {
		const c = camera;
		if (!c || !map) return;
		if (c.bounds) map.fitBounds(c.bounds, { padding: 48, maxZoom: 15, essential: true });
		else if (c.center) map.flyTo({ center: c.center, zoom: c.zoom ?? map.getZoom(), essential: true });
	});

	// Theme change: the fallback style has a dark flavor. The overlays take new colors.
	let lastFlavor: 'light' | 'dark' | null = null;
	$effect(() => {
		const f = flavor;
		if (lastFlavor === null || !map || !basemap) {
			lastFlavor = f;
			return;
		}
		if (f === lastFlavor) return;
		lastFlavor = f;
		const m = map;
		if (basemap.kind === 'local') basemap = { ...basemap, style: fallbackStyle(location.origin, f) };
		else if (basemap.kind === 'none') basemap = { ...basemap, style: emptyStyle(f) };
		// The CSS tokens change after this effect. Wait one frame before the colors are read.
		requestAnimationFrame(() => m.setStyle(basemap!.style, { diff: false }));
	});
</script>

<div class="map" bind:this={container} data-testid="map"></div>

<style>
	.map {
		position: absolute;
		inset: 0;
	}
	.map :global(.maplibregl-ctrl-top-right) {
		top: calc(var(--safe-top) + 64px);
	}
	.map :global(.maplibregl-ctrl-group button) {
		width: 40px;
		height: 40px;
		min-height: 40px;
		padding: 0;
	}
</style>
