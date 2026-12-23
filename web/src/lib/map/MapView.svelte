<!--
	Map view (PLAN.md section 9). MapLibre GL JS with:
	- basemap choice at start (OpenFreeMap, then the local PMTiles file, then no basemap),
	- a change to the local file when the primary tile host fails during use,
	- a new map after a lost WebGL context (phones drop the context in the background),
	- the listing and campground overlays (lib/map/layers.ts). No layer draws a photo.
	S5: no listing clusters, the outline of the selected Saved Area, the area draw mode,
	the camera of this tab (sessionStorage) and a view callback after each move.
-->
<script lang="ts" module>
	const EMPTY_FC: { type: 'FeatureCollection'; features: [] } = { type: 'FeatureCollection', features: [] };
</script>

<script lang="ts">
	import * as maplibregl from 'maplibre-gl';
	import type { GeoJSONSource, MapGeoJSONFeature, MapLayerMouseEvent, MapMouseEvent, StyleSpecification } from 'maplibre-gl';
	import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?url';
	import 'maplibre-gl/dist/maplibre-gl.css';
	import { onDestroy, onMount, untrack } from 'svelte';
	import { loadCards } from '../listing/cards';
	import PeekCard from '../listing/PeekCard.svelte';
	import { dollars } from '../mortgage/calc';
	import { getEstimate } from '../mortgage/estimates';
	import type { BasemapPref } from '../prefs';
	import { chooseBasemap, localBasemap, type Basemap, type BasemapKind } from './basemap';
	import {
		CONTEXT_RESTORE_WAIT_MS,
		EXTRACT_BOUNDS,
		FAILOVER_ERRORS,
		FAILOVER_WINDOW_MS,
		OPENFREEMAP_HOST
	} from './config';
	import { DEFAULT_VIEW, freeCenter, MOVE_MS, moveEase, NO_INSETS, readSessionCamera, revealShift, sameInsets, writeSessionCamera, type Insets } from './camera';
	import { DrawController, type DrawState } from './draw';
	import type { Bounds, PolygonGeometry } from './savedAreas';
	import { addSavedAreaLayers, readSavedAreaColor, SAVED_AREA, setSavedAreaData } from './layers/savedArea';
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
	import { SELECTED_LAYERS, selectedFilter, setPinnedData, stackIds } from './layers/listings';
	import { HoverDelay, type MapPeek } from './listingHover';
	import { CLICK_SLOP, HOVER_SLOP, around, hitBox, inBox, pickAt, type Box } from './pick';
	import { PEEKS, peekOf, type PeekContext } from './peeks';
	import { loadPhotos } from '../place/api';
	import { readView, shown } from '../place/photos';
	import { addPlaceLayers, PLACE_CLICK_LAYERS, PLACES, readPlaceColors, setPlaceData } from './layers/places';
	import { registerProtocols } from './protocols';
	import type { CameraRequest, Selection } from './types';
	// Drive with me: the location marker and the drive camera (lib/drive/mapDrive.ts).
	import { DriveMapLayer } from '../drive/mapDrive';
	import { LocateControl, type DriveAction } from './locate';
	import type { DriveView } from '../drive/layout';
	import type { DriveState } from '../drive/driving.svelte';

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
		visible: { listings: boolean; campgrounds: boolean };
		/** S5: the outline of the selected Saved Area. */
		areaOutline?: FeatureCollection;
		/** S5: the draw mode of a new Saved Area. */
		drawing?: boolean;
		ondrawn?: (g: PolygonGeometry) => void;
		ondrawpoints?: (n: number) => void;
		/** Owner, 2026-11-18: the live state of the draw: crossing segments and the pointer near the first point. */
		ondrawstate?: (s: DrawState) => void;
		/** Owner, 2026-11-18: new segments snap to roads, paths and natural lines. False: straight segments. */
		drawSnap?: boolean;
		/** S5: called after each move with the view bounds (west, south, east, north) and the zoom. */
		onview?: (bounds: Bounds, zoom: number) => void;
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
		/** The page labels of the hover cards: the place category labels and the name of the cluster rule. */
		peekText?: { category: (key: unknown) => string; rule: string };
		/** The selected listing and the listings of the open File that the filters hide (./pinned.ts). */
		pinned?: FeatureCollection;
		/** Round 4: the selected listing. Its marker is a large dark pill on top, with a short pulse. */
		selectedListing?: number | null;
		/** The map edges that the floating panels cover, in pixels. The map center is the center of the rest. */
		insets?: Insets;
		/** True while a person drags a panel edge. The map follows the insets with no ease. */
		instantInsets?: boolean;
		/** Drive with me: the car, the heading, the map bearing and the side listings. Null: no drive. */
		drive?: DriveView | null;
		/** The Drive state. The Locate button shows it (./locate.ts). */
		driveState?: DriveState;
		/** The Locate button starts, stops or continues Drive. A map move of the person while Drive is on pauses it. */
		ondriveaction?: (action: DriveAction | 'pause') => void;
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
		areaOutline = EMPTY_FC,
		drawing = false,
		ondrawn,
		ondrawpoints,
		ondrawstate,
		drawSnap = true,
		onview,
		flavor,
		basemapPref,
		camera,
		onselect,
		onbasemap,
		heat = null,
		onheat,
		optional = [],
		optionalOn = [],
		onoptional,
		selectedListing = null,
		pinned = EMPTY_FC,
		peekText = { category: () => 'Place', rule: '' },
		insets = NO_INSETS,
		instantInsets = false,
		drive = null,
		driveState = 'off',
		ondriveaction
	}: Props = $props();
	let locateCtl: LocateControl | null = null;
	/** True from the start to the end of a map move of a person (drag, pinch, wheel, keys, zoom buttons). */
	let gesture = false;
	/** The padding of the last map move. The map eases to a new padding when the insets change. */
	let padding: Insets = NO_INSETS;
	let heatCtl: PriceHeat | null = null;
	let optionalCtl: OptionalLayers | null = null;

	/** Each layer that takes a tap. The pick (./pick.ts) takes the one that draws on top. */
	const TAP_LAYERS: string[] = [
		'listings-selected',
		'listings-pinned',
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

	let draw: DrawController | null = null;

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

	type View = { center: [number, number]; zoom: number; bearing: number; pitch: number; bounds?: [[number, number], [number, number]] };

	function create(style: StyleSpecification, view: View) {
		const m = new maplibregl.Map({
			container,
			style,
			center: view.center,
			zoom: view.zoom,
			bearing: view.bearing,
			pitch: view.pitch,
			...(view.bounds ? { bounds: view.bounds, fitBoundsOptions: { padding: 48, maxZoom: 15 } } : {}),
			maxBounds: [
				[EXTRACT_BOUNDS[0][0] - 4, EXTRACT_BOUNDS[0][1] - 3],
				[EXTRACT_BOUNDS[1][0] + 4, EXTRACT_BOUNDS[1][1] + 3]
			],
			attributionControl: { compact: true },
			dragRotate: false,
			pitchWithRotate: false
		});
		m.touchZoomRotate.disableRotation();
		// The start center is the center of the free part of the map.
		padding = insets;
		m.setPadding(padding);
		m.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'top-right');
		// Owner, 2026-11-19: "Locate me" under the zoom buttons. The move uses the padding of the page.
		// A long press starts Drive. While Drive is on, the button stops it (./locate.ts).
		locateCtl = new LocateControl(
			(center, zoom) => {
				padding = insets;
				aimAt(m, { center, zoom }, insets);
			},
			(action) => ondriveaction?.(action)
		);
		locateCtl.setDrive(driveState);
		m.addControl(locateCtl, 'top-right');
		m.on('style.load', () => {
			// The cluster polygons come first, then the place and event layers. The listing layers draw above them.
			// The outline of the selected Saved Area draws below the places and the listings.
			addClusterLayers(m, clusters, clustersOn, clusterColor);
			addSavedAreaLayers(m, areaOutline, readSavedAreaColor());
			addPlaceLayers(m, places, readPlaceColors());
			addEventLayers(m, events, eventsOn, readEventColors());
			// AI-8b: the parcel polygon and the report items of the open listing. They draw below the listing pins.
			addAreaReportLayers(m, areaReportOverlay.data, readAreaReportColors());
			addOverlays(m, overlayData(), visible, readColors());
			applySelected(m, selectedListing, false);
			setPinnedData(m, pinned);
		});
		const report = () => {
			const b = m.getBounds();
			onview?.([b.getWest(), b.getSouth(), b.getEast(), b.getNorth()], m.getZoom());
		};
		m.on('moveend', () => {
			aim = null;
			const c = m.getCenter();
			writeSessionCamera({ center: [c.lng, c.lat], zoom: m.getZoom() });
			report();
		});
		m.once('load', report);
		m.on('error', onMapError);
		m.on('webglcontextlost', onContextLost);
		m.on('webglcontextrestored', onContextRestored);
		m.on('click', onClick);
		// Owner, 2026-11-18: a hover card on each map feature with a card. A move, a press or a pointer leave hides it.
		m.on('mousemove', onHover);
		m.on('mouseout', () => hover.hide());
		m.on('mousedown', () => {
			// The safety net of a click: keep the hovered pill, because hide() clears the card.
			pressed = peek && hoverAt?.key === peek.id ? hoverAt : null;
			hover.hide();
		});
		m.on('movestart', (e) => {
			hover.hide();
			// Only a move of a person has an original event. The moves of the app (follow, padding) have none.
			if (!e.originalEvent) return;
			gesture = true;
			// Owner, 2026-11-19: a map move of a person pauses Drive.
			if (driveState === 'on') ondriveaction?.('pause');
		});
		m.on('moveend', () => {
			if (!gesture) return;
			gesture = false;
			settle(m);
		});
		m.on('touchstart', () => hover.touch());
		for (const id of TAP_LAYERS) {
			// The draw mode owns the cursor (crosshair). No layer takes a hover or a click then.
			m.on('mouseenter', id, () => {
				if (!draw) m.getCanvas().style.cursor = 'pointer';
			});
			m.on('mouseleave', id, () => {
				if (!draw) m.getCanvas().style.cursor = '';
			});
		}
		map = m;
		draw?.stop();
		draw = null;
		if (drawing) startDraw(m);
		heatCtl?.destroy();
		heatCtl = new PriceHeat(m, (legend, error) => onheat?.(legend, error));
		heatCtl.setMeasure(heat);
		optionalCtl?.destroy();
		optionalCtl = new OptionalLayers(m, (info) => onoptional?.(info));
		optionalCtl.set(optional, optionalOn);
		exposeDebug();
	}

	function currentView(): View {
		if (!map) {
			// A camera request before the first map (for example a deep link) sets the start view.
			// Then the camera of this tab (a return from another page), then the default view.
			const start = readSessionCamera() ?? DEFAULT_VIEW;
			if (camera?.center) return { center: camera.center, zoom: camera.zoom ?? start.zoom, bearing: 0, pitch: 0 };
			if (camera?.bounds) {
				const [[w, s], [e, n]] = camera.bounds;
				return { center: [(w + e) / 2, (s + n) / 2], zoom: start.zoom, bearing: 0, pitch: 0, bounds: camera.bounds };
			}
			return { center: start.center, zoom: start.zoom, bearing: 0, pitch: 0 };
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
			id !== SAVED_AREA &&
			id !== 'draw-area' &&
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

	/** The map hover card (owner, 2026-11-18): the data of the feature, then the photo of a listing or a place. */
	let peek = $state<MapPeek | null>(null);
	let peekPhoto = $state<string | null>(null);
	/** The first mortgage line of a listing (owner, 2026-11-18): one cached estimate request for each hovered listing. */
	let peekMortgage = $state('');
	/** The feature of the hover pick and its screen box. */
	let hoverAt: { key: string; hit: MapGeoJSONFeature; box: Box } | null = null;
	/** hoverAt at the last press, when its card showed. */
	let pressed: { key: string; hit: MapGeoJSONFeature; box: Box } | null = null;
	/** The first ready photo of each hovered place, from the photo state that the server already has. */
	const placePhotos: Record<number, string | null> = {};
	const hover = new HoverDelay<MapPeek>((d) => {
		const was = peek?.id ?? null;
		peek = d;
		if (!d || d.id === was) return;
		peekPhoto = null;
		peekMortgage = '';
		const listingId = d.listingId;
		if (listingId !== undefined) {
			getEstimate(listingId)
				.then((e) => {
					if (peek?.id === d.id && e.conventional) peekMortgage = `Mortgage ${dollars(e.conventional.monthly.total)}/mo`;
				})
				.catch(() => {
					// The card shows no mortgage line when the estimate fails.
				});
			loadCards([listingId])
				.then((c) => {
					if (peek?.id === d.id) peekPhoto = c[0]?.thumb ?? null;
				})
				.catch(() => {
					// The card shows no photo when the card request fails.
				});
		}
		const placeId = d.placeId;
		if (placeId !== undefined) {
			if (Object.hasOwn(placePhotos, placeId)) {
				peekPhoto = placePhotos[placeId];
				return;
			}
			// A GET only reads the photo state. It never starts a Google search (the card does that with a POST).
			loadPhotos(placeId)
				.then((raw) => {
					const src = shown(readView(raw, placeId)).find((p) => p.state === 'ready')?.src ?? null;
					placePhotos[placeId] = src;
					if (peek?.id === d.id) peekPhoto = src;
				})
				.catch(() => {
					// The card shows no photo when the request fails.
				});
		}
	});

	/** A touch screen shows no hover card. */
	function canHover(): boolean {
		return typeof matchMedia === 'function' && matchMedia('(hover: hover) and (pointer: fine)').matches;
	}

	/** The layers with a hover card: each layer of PEEKS and the optional layers that are on. */
	function hoverLayers(): string[] {
		return [...Object.keys(PEEKS), ...(optionalCtl?.pointLayers() ?? [])];
	}

	function peekContext(): PeekContext {
		return { category: peekText.category, rule: peekText.rule, optional: (id, props) => optionalCtl?.peek(id, props) ?? null };
	}

	function onHover(e: MapMouseEvent): void {
		const m = map;
		if (!m || draw || !canHover() || m.isMoving() || e.originalEvent.buttons) {
			hover.hide();
			return;
		}
		// The click uses the same pick, so the card and the click show the same feature.
		const hit = pickAt(m, e.point.x, e.point.y, HOVER_SLOP, hoverLayers());
		const data = hit ? peekOf(hit, peekContext()) : null;
		if (!hit || !data) {
			hoverAt = null;
			hover.hide();
			return;
		}
		hoverAt = { key: data.key, hit, box: hitBox(m, hit, e.point.x, e.point.y) };
		hover.move({ ...data, id: data.key, x: e.originalEvent.clientX, y: e.originalEvent.clientY });
	}

	async function onClick(e: MapLayerMouseEvent) {
		const m = map;
		const held = pressed;
		pressed = null;
		hover.hide();
		if (!m || draw) return;
		// Safety net: a click in the box of the feature of the hover card opens that feature.
		if (held && inBox(held.box, e.point.x, e.point.y) && TAP_LAYERS.includes(held.hit.layer.id)) {
			await open(m, held.hit);
			return;
		}
		// The feature on top under the pointer: the same pick as the hover card.
		const hit = pickAt(m, e.point.x, e.point.y, CLICK_SLOP, TAP_LAYERS);
		if (!hit) {
			onselect(null);
			return;
		}
		await open(m, hit);
	}

	/** Open the card of one picked feature. */
	async function open(m: maplibregl.Map, hit: MapGeoJSONFeature): Promise<void> {
		const id = hit.layer.id;
		const geom = hit.geometry as unknown as { type: string; coordinates: [number, number] };
		if (id.startsWith('listings-')) {
			if (Number(hit.properties.stack_n) > 1) {
				const key = String(hit.properties.stack_key);
				onselect({ kind: 'stack', key, ids: stackIds(listings, key) });
			} else {
				onselect({ kind: 'listing', id: Number(hit.id ?? hit.properties.id) });
			}
			return;
		}
		if (id === 'places-clusters') {
			const source = m.getSource(PLACES) as GeoJSONSource;
			const zoom = await source.getClusterExpansionZoom(hit.properties.cluster_id as number);
			m.easeTo({ center: geom.coordinates, zoom });
			return;
		}
		if (id === 'events-points') {
			// Many series can share one venue point. Take each event pin at the point of the picked pin.
			const p = m.project(geom.coordinates);
			const pins = [hit, ...m.queryRenderedFeatures(around(p.x, p.y, 3), { layers: ['events-points'] })]
				.map((h) => ({ ...h.properties, id: Number(h.id ?? h.properties.id) }))
				.filter((q, i, all) => all.findIndex((r) => r.id === q.id) === i);
			onselect({ kind: 'events', pins });
			return;
		}
		if (id === 'amenity-clusters-fill') {
			onselect({ kind: 'cluster', id: String(hit.id ?? hit.properties.id) });
			return;
		}
		// A daily life place, a park or a campground: the place card. CH-9: the card shows the Plan notes of the place.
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
		hover.hide();
		heatCtl?.destroy();
		heatCtl = null;
		optionalCtl?.destroy();
		optionalCtl = null;
		destroyed = true;
		draw?.stop();
		draw = null;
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

	// S5: the outline of the selected Saved Area.
	$effect(() => {
		const data = areaOutline;
		if (map) setSavedAreaData(map, data);
	});

	// S5: the area draw mode.
	function startDraw(m: maplibregl.Map) {
		draw = new DrawController(m, {
			color: readSavedAreaColor(),
			ondone: (g) => {
				draw = null;
				ondrawn?.(g);
			},
			snap: untrack(() => drawSnap),
			onchange: (s) => {
				ondrawpoints?.(s.points);
				ondrawstate?.(s);
			},
			marker: (el, at) => new maplibregl.Marker({ element: el }).setLngLat(at).addTo(m)
		});
	}
	$effect(() => {
		const on = drawing;
		if (!map) return;
		if (on && !draw) startDraw(map);
		if (!on && draw) {
			draw.stop();
			draw = null;
		}
	});
	$effect(() => {
		const on = drawSnap;
		draw?.setSnap(on);
	});

	/** Close the drawn polygon. Returns false when it has fewer than three points. */
	export function finishDraw(): boolean {
		return draw?.finish() ?? false;
	}

	/** Remove the last drawn point. */
	export function undoDraw(): void {
		draw?.undo();
	}

	/** Make one drawn segment straight. */
	export function straightenDraw(i: number): void {
		draw?.straighten(i);
	}

	// Layer chips.
	$effect(() => {
		const v = { ...visible };
		if (!map) return;
		setGroupVisible(map, LISTING_LAYERS, v.listings);
		setGroupVisible(map, CAMPGROUND_LAYERS, v.campgrounds);
	});

	// Saved area, search result, map command and a listing from a link.
	// Each move carries the target padding, so a move during a panel change does not stop the padding change.
	$effect(() => {
		const c = camera;
		if (!c || !map) return;
		const m = map;
		untrack(() => {
			const pad = insets;
			const from = padding;
			padding = pad;
			aim = null;
			if (c.bounds) {
				const fit = m.cameraForBounds(c.bounds, { padding: grow(pad, 48), absolutePadding: true, maxZoom: 15 });
				if (fit?.center) {
					const center = maplibregl.LngLat.convert(fit.center).toArray() as [number, number];
					aimAt(m, { center, zoom: fit.zoom ?? m.getZoom() }, pad);
				}
			} else if (c.center && c.reveal) reveal(m, c.center, from, pad);
			else if (c.center) aimAt(m, { center: c.center, zoom: c.zoom ?? m.getZoom() }, pad);
		});
	});

	/** The target of the camera move in progress. A panel change during the move keeps this target. */
	let aim: { center: [number, number]; zoom: number; ease?: boolean } | null = null;

	function aimAt(m: maplibregl.Map, target: { center: [number, number]; zoom: number; ease?: boolean }, pad: Insets): void {
		if (target.ease) m.easeTo({ center: target.center, zoom: target.zoom, padding: pad, duration: MOVE_MS, easing: moveEase, essential: true });
		else m.flyTo({ center: target.center, zoom: target.zoom, padding: pad, essential: true });
		// A new move stops the old one. MapLibre then sends moveend, which clears aim. Set it after the call.
		aim = target;
	}

	// Owner, 2026-11-18: a panel opens or closes. The point at the center of the free part of the map stays at the
	// center of the new free part. MapLibre keeps the center point and eases the padding. Never a jump.
	// During a camera move (for example to a selected listing) the move keeps its target with the new padding.
	// A padding change during a map move of a person waits for the end of the move (settle), so that it does not stop the move.
	$effect(() => {
		const pad = insets;
		if (!map || sameInsets(pad, padding) || gesture) return;
		padding = pad;
		const m = map;
		untrack(() => {
			if (aim && m.isMoving()) aimAt(m, { ...aim, ease: true }, pad);
			else m.easeTo({ padding: pad, center: m.getCenter(), duration: instantInsets ? 0 : MOVE_MS, easing: moveEase });
		});
	});

	/**
	 * The end of a map move of a person. Apply a padding change that waited. A paused Drive is a normal map,
	 * so the map also turns back to north-up (a person cannot turn this map).
	 */
	function settle(m: maplibregl.Map): void {
		const pad = insets;
		const north = driveState === 'paused' && m.getBearing() !== 0;
		if (sameInsets(pad, padding) && !north) return;
		padding = pad;
		m.easeTo({ padding: pad, center: m.getCenter(), ...(north ? { bearing: 0 } : {}), duration: MOVE_MS, easing: moveEase });
	}

	function grow(p: Insets, by: number): Insets {
		return { left: p.left + by, right: p.right + by, top: p.top + by, bottom: p.bottom + by };
	}

	/** Round 4: ease the map only when the point is outside the free part after the panel change. The zoom stays. */
	function reveal(m: maplibregl.Map, center: [number, number], from: Insets, pad: Insets): void {
		const canvas = m.getCanvas();
		const size: [number, number] = [canvas.clientWidth, canvas.clientHeight];
		const p = m.project(center);
		// The padding change moves each point by the change of the free center.
		const a = freeCenter(size, from);
		const b = freeCenter(size, pad);
		const shift = revealShift([p.x + b[0] - a[0], p.y + b[1] - a[1]], size, pad);
		if (shift) aimAt(m, { center, zoom: m.getZoom(), ease: true }, pad);
		else if (!sameInsets(from, pad)) m.easeTo({ padding: pad, center: m.getCenter(), duration: MOVE_MS, easing: moveEase });
	}

	let pulseFrame = 0;
	/** Show the selected listing on top. A pulse ring of 1.5 s marks a new selection. */
	function applySelected(m: maplibregl.Map, id: number | null, pulse: boolean): void {
		for (const l of SELECTED_LAYERS) if (m.getLayer(l)) m.setFilter(l, selectedFilter(id) as never);
		cancelAnimationFrame(pulseFrame);
		if (!pulse || id === null || !m.getLayer('listings-selected-pulse')) return;
		if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return;
		const start = performance.now();
		const step = (t: number) => {
			if (!m.getLayer('listings-selected-pulse')) return;
			const k = (t - start) / 1500;
			const phase = k >= 1 ? 1 : (k * 2) % 1;
			m.setPaintProperty('listings-selected-pulse', 'circle-radius', 10 + 30 * phase);
			m.setPaintProperty('listings-selected-pulse', 'circle-stroke-opacity', k >= 1 ? 0 : 0.8 * (1 - phase));
			m.setPaintProperty('listings-selected-pulse', 'circle-opacity', k >= 1 ? 0 : 0.15 * (1 - phase));
			if (k < 1) pulseFrame = requestAnimationFrame(step);
		};
		pulseFrame = requestAnimationFrame(step);
	}

	$effect(() => {
		const id = selectedListing;
		if (map) applySelected(map, id, true);
	});

	$effect(() => {
		const data = pinned;
		if (map) setPinnedData(map, data);
	});

	// Drive with me (lib/drive/mapDrive.ts): the location marker, the side tags and the drive camera.
	// The drive camera uses the insets of the page (lib/drive/layout.ts). No drive: the map turns back to north-up.
	// A new map after a lost context gets a new drive layer at the next GPS fix.
	let driveLayer: DriveMapLayer | null = null;
	$effect(() => {
		const d = drive;
		untrack(() => {
			const m = map;
			if (driveLayer && (!d || driveLayer.map !== m)) {
				try {
					driveLayer.stop();
				} catch {
					// The old map can be gone already.
				}
				driveLayer = null;
			}
			if (!d || !m) return;
			locateCtl?.setFix(d.pos, d.accuracy);
			driveLayer ??= new DriveMapLayer(m, () => insets);
			// A paused Drive does not move the camera. The padding then follows the insets effect.
			if (d.follow) padding = insets;
			driveLayer.update(d);
		});
	});

	// The Locate button shows the Drive state: the Stop icon while Drive is on (./locate.ts).
	$effect(() => {
		const s = driveState;
		untrack(() => locateCtl?.setDrive(s));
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
{#if peek}
	{@const listing = peek.kind === 'listing'}
	<PeekCard
		testid={listing ? 'listing-peek' : 'map-peek'}
		listingId={listing ? (peek.listingId ?? null) : null}
		kind={peek.kind}
		x={peek.x}
		mid={peek.y}
		photo={peekPhoto}
		icon={listing ? '⌂' : null}
		title={peek.title}
		lines={listing ? [...peek.lines, peekMortgage] : peek.lines}
	/>
{/if}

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
	/* "Locate me" (./locate.ts): one round button. Its error note shows to the left of it. */
	.map :global(.scout-locate) {
		position: relative;
		border-radius: 50%;
	}
	/* A long press starts Drive: no text selection, no iPhone callout and no browser gesture on the button. */
	.map :global(.scout-locate button) {
		border-radius: 50%;
		-webkit-touch-callout: none;
		-webkit-user-select: none;
		user-select: none;
		touch-action: none;
	}
	/* Drive is on: the button shows a Stop icon (a red square). */
	.map :global(.scout-locate button.scout-locate-stop .maplibregl-ctrl-icon) {
		background-image: none;
		display: grid;
		place-items: center;
	}
	.map :global(.scout-locate button.scout-locate-stop .maplibregl-ctrl-icon::before) {
		content: '';
		width: 14px;
		height: 14px;
		border-radius: 3px;
		background: #d93025;
	}
	.map :global(.scout-locate-note) {
		position: absolute;
		top: 50%;
		right: calc(100% + 8px);
		transform: translateY(-50%);
		padding: 6px 10px;
		border-radius: 999px;
		background: var(--surface, #fff);
		color: var(--text, #111);
		border: 1px solid var(--border, #ddd);
		box-shadow: var(--shadow, 0 1px 4px rgb(0 0 0 / 0.3));
		font-size: 0.85rem;
		white-space: nowrap;
		pointer-events: none;
	}
</style>
