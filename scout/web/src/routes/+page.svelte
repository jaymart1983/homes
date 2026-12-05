<!--
	Map (start view). AiR rebuild, stream S5 (AIR-PLAN section 4, "S5 Map"), floating layout of the owner (2026-11-18).
	The map is the background of each part. Each part floats over it:
	- Top bar: the Profile button (layout), the Layers pill and one pill for each layer that is on,
	  the Saved Areas dropdown and the master search (addresses, areas, places and Files).
	  A phone shows two rows: Saved Areas and the search, then the pills. A long press on "Locate me" starts Drive.
	- The File tiles at the right edge (a strip at the bottom on a phone) and the File window next to them.
	- The AiR bubble in the lower left corner. The listing panel and the other cards.
	A panel that opens or closes keeps the map point at the center of the free part of the map (lib/shell/layout.ts).
	The listing filters apply in the browser (lib/listing/filters.ts). The search uses local data only.
	A link /?listing=<id> opens one listing (the Feed uses it).
	DL-01: the deep links of section 7.5 open this page with ?c=, ?layers= and ?sel=<type>:<id>
	(lib/links/deeplink.ts). sel=place:<id> selects a campground. sel=area:<slug> fits the map to the area.
	The page writes the map scope of AiR (lib/scope) and listens to the map commands.
-->
<script lang="ts">
	import { page } from '$app/state';
	import { onMount, untrack } from 'svelte';
	import { api, errorText } from '../lib/api';
	import DetailPanel from '../lib/components/DetailPanel.svelte';
	import DriveMode from '../lib/drive/DriveMode.svelte';
	import { driveMode } from '../lib/drive/driving.svelte';
	import { COLUMN_SHARE, driveInsets, driveWide, type DriveView } from '../lib/drive/layout';
	import AirBubble from '../lib/air/AirBubble.svelte';
	import { airBubble } from '../lib/air/bubble.svelte';
	import { aiMapFilter, boundsOf, chipText, onlyIds, type AiMapFilter } from '../lib/air/mapFilter.svelte';
	import FileStack from '../lib/files/FileStack.svelte';
	import FilesFilter from '../lib/files/FilesFilter.svelte';
	import FileView from '../lib/files/FileView.svelte';
	import { filesStore } from '../lib/files/files.svelte';
	import { filesByListing, tabHues } from '../lib/files/listingFiles';
	import { TILE_HALF, TILE_PEEK } from '../lib/files/tileLook';
	import { DESK_MIN, FILE_GAP, fileMax, fileMin, fileWidth, filesWidth, LISTING_MAX, LISTING_W, listingWidth, mapInsets } from '../lib/shell/layout';
	import ResizeEdge from '../lib/shell/ResizeEdge.svelte';
	import { widths } from '../lib/shell/widths.svelte';
	import FilterSheet from '../lib/listing/FilterSheet.svelte';
	import { applyFilters, changedCount, isoDate, loadFilters, saveFilters, type ListingFilters } from '../lib/listing/filters';
	import ListingPanel from '../lib/listing/ListingPanel.svelte';
	import { favoritedBy, listingMarks } from '../lib/listing/marks.svelte';
	import { session } from '../lib/session.svelte';
	import { viewedListings } from '../lib/listing/viewed.svelte';
	import StackList from '../lib/listing/StackList.svelte';
	import type { BasemapKind } from '../lib/map/basemap';
	import { parseFocus, readSessionCamera } from '../lib/map/camera';
	import { EMPTY, listingCounts, type FeatureCollection } from '../lib/map/layers';
	import { prepareListings } from '../lib/map/layers/listings';
	import { cardIds, pinIds, pinnedFeatures } from '../lib/map/pinned';
	import { loadCards, type ListingCard } from '../lib/listing/cards';
	import MapView from '../lib/map/MapView.svelte';
	import HeatLegendView from '../lib/map/HeatLegend.svelte';
	import { HEAT_OFF, loadHeatConfig, type HeatConfig, type HeatLegend, type HeatMeasure } from '../lib/map/heat';
	import OptionalInfoCard from '../lib/map/OptionalInfo.svelte';
	import { CHIP_LABELS, getOptionalPrefs, loadOptionalLayers, setOptionalPrefs, type OptionalInfo, type OptionalLayer } from '../lib/map/optional';
	import SavedAreas from '../lib/map/SavedAreas.svelte';
	import AreaCard from '../lib/map/AreaCard.svelte';
	import DrawBar from '../lib/map/DrawBar.svelte';
	import type { DrawState } from '../lib/map/draw';
	import { filterToArea } from '../lib/map/areaFilter';
	import { cameraFor, loadAreas, outline, sameAreas, type Bounds, type PolygonGeometry, type SavedArea } from '../lib/map/savedAreas';
	import type { CameraRequest, Selection } from '../lib/map/types';
	import { parseLayers, parseSel } from '../lib/links/deeplink';
	import { getBasemapPref, getLayerPrefs, setLayerPrefs } from '../lib/prefs';
	import { buildIndex, type Area, type SearchHit } from '../lib/search/search';
	import { syncPush } from '../lib/push/push';
	import SearchBox from '../lib/search/SearchBox.svelte';
	import { buildScope } from '../lib/scope/build';
	import { mapCommands, mapScope } from '../lib/scope/scope.svelte';
	import { theme } from '../lib/theme.svelte';
	// UI-02: place, event and campground layers, the layer sheet by group, the place and event cards.
	import EventDates from '../lib/map/layers/EventDates.svelte';
	import { buildGroups, chipLabel, readPrefs, windowOf, writePrefs, type PlaceLayerPrefs } from '../lib/map/layers/groups';
	import LayerPill from '../lib/map/layers/LayerPill.svelte';
	import LayerPopover from '../lib/map/layers/LayerPopover.svelte';
	import LayerSheet from '../lib/map/layers/LayerSheet.svelte';
	import { categoryColor, mergePlaces, withHidden, withStatus } from '../lib/map/layers/places';
	import { eventPins, loadCategories, loadEvents, loadPlaces, type PlaceCategory } from '../lib/place/api';
	import type { EventWindow } from '../lib/place/dates';
	import EventCard from '../lib/place/EventCard.svelte';
	import PlaceCard from '../lib/place/PlaceCard.svelte';
	import type { PlaceStatus } from '../lib/place/status';
	// AI-11b: amenity clusters. The controls, the polygons of the active rule, the cluster card, the listing filter.
	import { loadControls, loadListingDistances, queryClusters, readClusterPrefs, serverChoice, writeClusterPrefs, type ClusterProps, type Controls, type ListingDistances } from '../lib/cluster/api';
	import ClusterCard from '../lib/cluster/ClusterCard.svelte';
	import { debouncer, INTENT_COLOR, normalizeParams, sameParams, type ClusterParams } from '../lib/cluster/rules';
	import Clusters, { type ClusterChoice } from '../lib/map/Clusters.svelte';

	let listings = $state<FeatureCollection>(EMPTY);
	let campgrounds = $state<FeatureCollection>(EMPTY);
	let areas = $state<Area[]>([]);
	const saved = getLayerPrefs();
	// DL-01: a link turns on its layers for this view only. The saved layer choice does not change.
	const linkSel = parseSel(page.url.searchParams.get('sel'));
	const linkLayers = parseLayers(page.url.searchParams.get('layers'));
	let visible = $state({
		listings: saved.listings !== false || linkLayers.includes('listings'),
		campgrounds: saved.campgrounds !== false || linkLayers.includes('campgrounds')
	});
	let selection = $state<Selection | null>(null);
	let camera = $state<CameraRequest | null>(null);
	let notice = $state<string | null>(null);
	let basemapKind = $state<BasemapKind | null>(null);
	let loadError = $state('');
	// Owner, 2026-11-18: the Area choice of the old filter is gone. The Saved Areas of the Layers popover replace it.
	let filters = $state<ListingFilters>({ ...loadFilters(), area_ids: [] });
	const basemapPref = getBasemapPref();
	let mapView = $state<ReturnType<typeof MapView> | null>(null);

	/** The pill whose filters are open: a layer key, or null. */
	let openPill = $state<string | null>(null);

	let clusterDistances = $state<ListingDistances | null>(null);
	// Owner, 2026-11-18: a selected Saved Area hides the listings outside its shape (lib/map/areaFilter.ts).
	// Drive with me shows the listings near the car, also outside the selected Saved Area.
	// Owner, 2026-11-19: the map filter of AiR or AiF (lib/air/mapFilter.svelte.ts) replaces the listing filters
	// and the Saved Area limit while it is on. The map shows exactly the listings that the AI found.
	let aiFilter = $derived(aiMapFilter.current);
	let aiIds = $derived(aiFilter ? new Set(aiFilter.ids) : null);
	let shown = $derived.by(() =>
		aiIds
			? onlyIds(listings, aiIds)
			: filterToArea(
					applyFilters(listings, filters, { areaIds: null, dismissed: listingMarks.dismissed, today: isoDate(new Date()), clusterDistances, favoritedBy: favoritedBy(listingMarks.rows, session.user?.id ?? null) }),
					driveMode.on ? null : savedArea?.geometry
				)
	);
	// A new AI map filter fits the map to its listings, with the insets of the open panels.
	let fitNonce = 0;
	$effect(() => {
		const f = aiFilter;
		if (!f || f.nonce === fitNonce || !listings.features.length) return;
		fitNonce = f.nonce;
		const box = boundsOf(untrack(() => shown));
		if (!box) return;
		const [[w, s], [e, n]] = box;
		untrack(() => (camera = w === e && s === n ? { center: [w, s], zoom: Math.max(15, mapZoom()), nonce: Date.now() } : { bounds: box, nonce: Date.now() }));
	});
	// The Files of each listing: a File tab on its pill, and a half-pulled tile while it is selected.
	let byListing = $derived(filesByListing(filesStore.tiles));
	let mapData = $derived(prepareListings(shown, listingMarks.favorites, viewedListings.ids, new Date(), listingMarks.aiOnly, tabHues(byListing)));
	// Owner, 2026-11-18: the selected listing and the listings of the open File always show (lib/map/pinned.ts).
	let selectedId = $derived(selection?.kind === 'listing' ? selection.id : null);
	let openFileListings = $derived(filesStore.openId === null ? [] : (filesStore.tiles.find((t) => t.id === filesStore.openId)?.listing_ids ?? []));
	let pins = $derived(pinIds(selectedId, openFileListings));
	let shownIds = $derived(new Set(mapData.features.map((f) => Number(f.id))));
	let pinCards = $state<ListingCard[]>([]);
	$effect(() => {
		const want = cardIds(pins, shownIds, listings.features);
		if (!want.length || want.every((id) => pinCards.some((c) => c.id === id))) return;
		loadCards(want)
			.then((c) => (pinCards = c))
			.catch(() => {
				// No card: the listing gets no pinned pill.
			});
	});
	let pinned = $derived(pinnedFeatures(pins, selectedId, shownIds, listings.features, pinCards));
	$effect(() => {
		const s = selection;
		const ids = s?.kind === 'listing' ? (byListing.get(s.id) ?? []) : [];
		untrack(() => (filesStore.pulled = ids));
	});
	// The map draws an opened listing pink.
	$effect(() => {
		const s = selection;
		if (s?.kind === 'listing') untrack(() => viewedListings.add(s.id));
	});
	let counts = $derived(listingCounts(shown));
	let changed = $derived(changedCount(filters));
	/** The badge of the Filter button: the listing filters and the Files filter choices that are not the default. */
	let filterCount = $derived(changed + filesStore.filterCount);
	// MOB-01: "Drive with me". The mode uses the filtered listings that the map shows.
	// Owner, 2026-11-19: the "Locate me" button starts, pauses and stops Drive (lib/map/locate.ts, lib/drive/driving.svelte.ts).
	let driving = $derived(driveMode.on);
	// True while the map follows the car. A paused Drive is a normal map with the location dot.
	let following = $derived(driveMode.following);
	// The height of the Drive overlay. An open panel stays above the overlay (CSS variable --drive-h).
	let driveHeight = $state(0);
	// Owner, 2026-11-18: the car, the heading and the side listings for the map (lib/drive/mapDrive.ts).
	let driveView = $state<DriveView | null>(null);

	// S5: Saved Areas. The selection is in localStorage. The outline of the selected area draws on the map.
	let savedAreas = $state<SavedArea[]>([]);
	// Owner, 2026-11-18: All by default. The choice of the person is on the server (/api/prefs, map.saved_area).
	let savedAreaId = $state<number | null>(null);
	let savedArea = $derived(savedAreas.find((a) => a.id === savedAreaId) ?? null);
	let areaOutline = $derived(outline(savedArea));
	let pendingArea = $state<PolygonGeometry | null>(null);
	let drawing = $state(false);
	let drawPoints = $state(0);
	let drawSnap = $state(true);
	let drawState = $state<DrawState | null>(null);
	// The map view after each move (250 ms debounce). The scope and "Save current view" use it.
	let viewBounds = $state<Bounds | null>(null);
	let viewZoom = $state<number | null>(null);
	let viewTimer: ReturnType<typeof setTimeout> | null = null;

	// OPT-HEAT: optional price heat layer. The layer shows in Layers only when the server switch is on.
	let heatConfig = $state<HeatConfig>(HEAT_OFF);
	let heatOn = $state(saved.heat === true);
	let heatKind = $state<HeatMeasure>('price');
	let heatLegend = $state<HeatLegend | null>(null);
	let heatError = $state('');
	let heatMeasure = $derived<HeatMeasure | null>(heatConfig.enabled && heatOn ? heatKind : null);

	// OPT-LAYERS: optional crime, air quality and weather layers. A layer shows in Layers only when it is on at the server.
	let optLayers = $state<OptionalLayer[]>([]);
	let optOn = $state<string[]>(getOptionalPrefs());
	let optInfo = $state<OptionalInfo | null>(null);

	// UI-02 state. The browser keeps the layer choice. Each place category loads on its first use.
	let placePrefs = $state<PlaceLayerPrefs>(readPrefs());
	let eventWindow = $state<EventWindow>(windowOf(readPrefs()));
	let categories = $state<PlaceCategory[]>([]);
	let loadedPlaces = $state<Record<string, FeatureCollection>>({});
	let events = $state<FeatureCollection>(EMPTY);
	let eventsNote = $state('');
	let layersOpen = $state(false);
	/** Categories with a request sent. A plain object: the view does not depend on it. */
	const requested: Record<string, true> = {};

	let places = $derived(mergePlaces(loadedPlaces, placePrefs.categories, placePrefs.hideClosed, placePrefs.showUnverified === true));
	// The master search: listing addresses, areas, the loaded places and the File titles.
	let index = $derived(buildIndex(listings, areas, [campgrounds, ...Object.values(loadedPlaces)], filesStore.tiles));

	onMount(() => {
		viewedListings.load();
		syncPush().catch(() => {
			// The next app start tries again. Admin > Settings > Connected devices shows the state.
		});
		const ctrl = new AbortController();
		const signal = ctrl.signal;
		Promise.all([
			api<FeatureCollection>('/api/listings.geojson', { signal }),
			api<FeatureCollection>('/api/places.geojson?category=campground', { signal })
		])
			.then(([l, c]) => {
				listings = l;
				campgrounds = c;
				if (linkSel?.kind === 'place') selectPlace(Number(linkSel.key));
			})
			.catch((err) => {
				if (!signal.aborted) loadError = errorText(err);
			});
		loadHeatConfig(signal).then((c) => (heatConfig = c));
		loadOptionalLayers(signal).then((l) => (optLayers = l));
		api<{ areas: Area[] }>('/api/areas', { signal })
			.then((r) => {
				areas = r.areas;
				if (linkSel?.kind === 'area') showArea(linkSel.key);
			})
			.catch(() => {
				// The search then finds listing addresses only. The filter sheet shows no area.
			});
		const pref = api<{ prefs: Record<string, unknown> }>('/api/prefs', { signal })
			.then((r) => r.prefs['map.saved_area'])
			.catch(() => null);
		Promise.all([loadAreas(signal), pref])
			.then(([list, want]) => {
				savedAreas = list;
				const sel = list.find((a) => a.id === want) ?? null;
				savedAreaId = sel?.id ?? null;
				// A new map start with no link and no camera of this tab fits the selected area.
				if (sel && !startsElsewhere) camera = cameraFor(sel);
			})
			.catch(() => {
				// The dropdown then shows no saved area.
			});
		listingMarks.load(signal).catch(() => {
			// The map then shows no favorite color and hides no "not for us" row.
		});
		const fromLink = Number(page.url.searchParams.get('listing'));
		if (Number.isInteger(fromLink) && fromLink > 0) selection = { kind: 'listing', id: fromLink };
		// Read-only handle for the browser tests: a copy of the AiR map scope. It holds no secret.
		(window as unknown as { __scoutScope?: unknown }).__scoutScope = { snapshot: () => mapScope.snapshot() };
		// AiR and the Files drawer move the map with these commands.
		const off = mapCommands.on((cmd) => {
			if (cmd.kind === 'flyTo') camera = { ...cmd.camera, nonce: Date.now() };
			else if (cmd.kind === 'areaSaved') void reloadAreas(cmd.id);
			else showListing(cmd.id, cmd.fromFile === true);
		});
		// AiR or AiF can save an area in a thread that is not open. A slow poll shows it with no reload.
		const areaPoll = setInterval(() => {
			if (document.visibilityState === 'visible') void reloadAreas(null);
		}, AREA_POLL_MS);
		return () => {
			ctrl.abort();
			off();
			clearInterval(areaPoll);
			if (viewTimer) clearTimeout(viewTimer);
		};
	});

	// Fly to a listing that a link opened, after the data arrives.
	let flewTo: number | null = null;
	$effect(() => {
		const s = selection;
		const data = listings;
		if (s?.kind !== 'listing' || flewTo === s.id || !data.features.length) return;
		const c = pointOf(data, s.id);
		if (c && page.url.searchParams.get('listing') === String(s.id)) {
			flewTo = s.id;
			untrack(() => (camera = { center: c, zoom: 15, nonce: Date.now() }));
		}
	});

	function pointOf(data: FeatureCollection, id: number): [number, number] | null {
		const f = data.features.find((x) => Number(x.id ?? x.properties?.id) === id);
		return f?.geometry?.type === 'Point' ? (f.geometry.coordinates as [number, number]) : null;
	}

	// The window size for the floating layout.
	let winW = $state(1280);
	let winH = $state(800);
	let desk = $derived(winW >= DESK_MIN);

	/** True when a File window shows next to the map (desktop). The File then stays open for a listing. */
	function fileOpen(): boolean {
		return filesStore.shown && window.innerWidth >= DESK_MIN;
	}

	/**
	 * Select a listing (a map command of AiR, AiF, a File link, a card or a tile address).
	 * An open File stays on a desktop: no remount and no scroll change. The expanded File goes back to the window.
	 * The listing panel opens left of the File. On a phone the listing sheet covers the File. The File shows again
	 * when the listing closes.
	 * fromFile: a link in the File. The map moves only when the marker is hidden. Else the map centers the listing.
	 */
	function showListing(id: number, fromFile = false) {
		const c = pointOf(listings, id);
		filesStore.expanded = false;
		if (filesStore.shown && !fileOpen()) filesStore.hide();
		selection = { kind: 'listing', id };
		if (!c) return;
		camera = fromFile && fileOpen() ? { center: c, reveal: true, nonce: Date.now() } : { center: c, zoom: Math.max(15, mapZoom()), nonce: Date.now() };
	}

	/** Half-pulled tiles take more room at the right edge. The File window and the listing panel move left for them. */
	let pull = $derived(desk && filesStore.pulled.length ? TILE_HALF : 0);
	/** The widths that the person dragged (lib/shell/widths.svelte.ts). layout.ts clamps them. */
	let wants = $derived({ file: widths.file, listing: widths.listing, air: widths.air });
	$effect(() => {
		void session.user?.id;
		untrack(() => widths.load());
	});
	/** The map edges that the floating panels cover. A change eases the map and keeps its center point. */
	// Owner, 2026-11-18: with no open panel the drive mode sets the insets: the side columns and the look-ahead.
	let insets = $derived(
		following && selection === null
			? driveInsets(winW, winH, driveHeight + 8)
			: mapInsets({ width: winW, height: winH, fileOpen: filesStore.shown, listingOpen: selection?.kind === 'listing', airOpen: airBubble.open, pull, wants })
	);

	/**
	 * Owner bug, 2026-11-18: the map controls (zoom) sit in the free part of the map, CTRL_MARGIN px from its right
	 * edge. The edge comes from the insets of the camera padding, so the controls never go under the listing pane,
	 * the File window or the half-pulled tiles. In the wide drive mode they stay left of the right drive column.
	 */
	const CTRL_MARGIN = 12;
	let ctrlRight = $derived(Math.max(insets.right, following && driveWide(winW) ? Math.round(winW * COLUMN_SHARE) : 0) + CTRL_MARGIN);

	function mapZoom(): number {
		return viewZoom ?? 0;
	}

	// The File shows again when the listing that covered it (phone) closes.
	$effect(() => {
		if (selection?.kind !== 'listing' && filesStore.openId !== null && !filesStore.shown) untrack(() => filesStore.show());
	});

	function setFilters(f: ListingFilters) {
		// A saved search from before can hold area ids. The Saved Areas of the map replace them.
		f = { ...f, area_ids: [] };
		// A filter choice of the person ends the AI map filter. The map then shows the filters of the person.
		aiMapFilter.clear();
		filters = f;
		saveFilters(f);
	}

	// A map link (section 7.5 form ?c=<lat>,<lon>,<zoom>) sets the start view.
	const focus = parseFocus(page.url);
	if (focus) camera = { center: focus.center, zoom: focus.zoom, nonce: Date.now() };
	/** True when a link or the camera of this tab sets the start view. A selected saved area then does not move the map. */
	const startsElsewhere = !!focus || !!linkSel || page.url.searchParams.has('listing') || readSessionCamera() !== null;

	function selectPlace(id: number) {
		const f = campgrounds.features.find((x) => Number(x.id ?? x.properties?.id) === id);
		if (!f) {
			notice = 'The map does not show the place of this link.';
			return;
		}
		visible = { ...visible, campgrounds: true };
		selection = { kind: 'campground', properties: { ...f.properties, id } };
	}

	function showArea(slug: string) {
		const a = areas.find((x) => x.slug === slug);
		if (!a) {
			notice = 'The area of this link does not exist.';
			return;
		}
		if (a.west !== null && a.south !== null && a.east !== null && a.north !== null) {
			camera = { bounds: [[a.west, a.south], [a.east, a.north]], nonce: Date.now() };
		} else if (a.label_lat !== null && a.label_lon !== null) {
			camera = { center: [a.label_lon, a.label_lat], zoom: 12, nonce: Date.now() };
		}
	}

	// S5: Saved Areas.
	const AREA_POLL_MS = 60_000;

	/** Load the Saved Areas again. show: the id of a new area of AiR or AiF. The map selects it and fits it. */
	async function reloadAreas(show: number | null): Promise<void> {
		try {
			const list = await loadAreas();
			if (!sameAreas(list, savedAreas)) savedAreas = list;
			const area = show === null ? null : list.find((a) => a.id === show);
			if (area) selectArea(area);
		} catch {
			// The dropdown keeps the old list. The next poll tries again.
		}
	}

	function selectArea(a: SavedArea | null, fly = true) {
		savedAreaId = a?.id ?? null;
		void api('/api/prefs/map.saved_area', { method: 'PUT', body: { value: savedAreaId } }).catch(() => {
			// The choice applies to this page view. The next choice saves again.
		});
		if (a && fly) camera = cameraFor(a);
	}

	function startDraw() {
		pendingArea = null;
		drawPoints = 0;
		drawState = null;
		openPill = null;
		drawing = true;
	}

	function finishDraw() {
		mapView?.finishDraw();
	}

	function onview(b: Bounds, z: number) {
		if (viewTimer) clearTimeout(viewTimer);
		viewTimer = setTimeout(() => {
			viewBounds = b;
			viewZoom = z;
		}, 250);
	}

	// UI-02: the category list for the layer sheet. A failure leaves the place groups empty, with no alert.
	onMount(() => {
		const ctrl = new AbortController();
		loadCategories(ctrl.signal)
			.then((r) => (categories = r.categories))
			.catch(() => {
				// The layer sheet then shows "No places yet".
			});
		return () => ctrl.abort();
	});

	// UI-02: load each place category that is on, one time.
	$effect(() => {
		for (const key of placePrefs.categories) {
			if (requested[key]) continue;
			requested[key] = true;
			loadPlaces(key)
				.then((fc) => (loadedPlaces = { ...loadedPlaces, [key]: fc }))
				.catch((err) => {
					delete requested[key];
					loadError = errorText(err);
				});
		}
	});

	// UI-02: load the event pins of the date window when the event layer is on.
	$effect(() => {
		const on = placePrefs.events;
		const w = eventWindow;
		if (!on) return;
		const ctrl = new AbortController();
		eventsNote = 'Loading the events…';
		loadEvents(w, ctrl.signal)
			.then((fc) => {
				events = fc;
				eventsNote = fc.features.length ? '' : 'No events in these dates.';
			})
			.catch((err) => {
				if (!ctrl.signal.aborted) eventsNote = errorText(err);
			});
		return () => ctrl.abort();
	});

	// AI-11b state. The browser keeps the cluster choice. The polygons come from one query for each change.
	const clusterSaved = readClusterPrefs();
	let clustersOn = $state(clusterSaved.on);
	let clusterChoice = $state<ClusterChoice>({
		active: clusterSaved.active,
		params: normalizeParams(clusterSaved.params),
		intent: clusterSaved.intent,
		color: clusterSaved.color
	});
	let clusterControls = $state<Controls | null>(null);
	let clusterData = $state<FeatureCollection>(EMPTY);
	let clusterNote = $state('');
	let clustersOpen = $derived(openPill === 'clusters');
	let clusterColor = $derived(clusterChoice.color ?? INTENT_COLOR[clusterChoice.intent]);
	let clusterCtrl: AbortController | null = null;

	function runClusterQuery(params: ClusterParams) {
		clusterCtrl?.abort();
		const ctrl = new AbortController();
		clusterCtrl = ctrl;
		queryClusters(params, ctrl.signal)
			.then((fc) => {
				clusterData = fc;
				clusterNote = '';
			})
			.catch((err) => {
				if (!ctrl.signal.aborted) clusterNote = errorText(err);
			});
	}
	/** One query 300 ms after the last change of a control (design section 7.6). */
	const clusterQuery = debouncer(runClusterQuery);

	function saveClusterPrefs() {
		writeClusterPrefs({ on: clustersOn, active: clusterChoice.active, params: clusterChoice.params, intent: clusterChoice.intent, color: clusterChoice.color });
	}

	function setClusterChoice(c: ClusterChoice) {
		const changed = JSON.stringify(c.params) !== JSON.stringify(clusterChoice.params);
		clusterChoice = c;
		saveClusterPrefs();
		if (changed && clustersOn) {
			clusterNote = 'Loading…';
			clusterQuery.push(c.params);
		}
	}

	function setClustersOn(on: boolean) {
		clustersOn = on;
		saveClusterPrefs();
		if (on) {
			clusterNote = 'Loading…';
			if (!clusterControls && clusterChoice.active !== 'custom') {
				// The first query waits for the server values of the rule.
				startQueryWaits = true;
				fetchControls();
			} else {
				clusterQuery.push(clusterChoice.params);
				fetchControls();
			}
		} else {
			clusterQuery.cancel();
			clusterCtrl?.abort();
			if (selection?.kind === 'cluster') selection = null;
			if (openPill === 'clusters') openPill = null;
		}
	}

	/**
	 * Replace a stored choice "rule:<id>" or "preset:<key>" with the server values of that rule.
	 * The other person can change a rule or a preset on another device. Return true when the values changed.
	 */
	function syncClusterChoice(c: Controls): boolean {
		const server = serverChoice(c, clusterChoice.active);
		if (server === undefined) return false;
		if (server === null) {
			// The rule does not exist. The values stay as a custom rule.
			clusterChoice = { ...clusterChoice, active: 'custom' };
			saveClusterPrefs();
			return false;
		}
		const changed = !sameParams(server.params, clusterChoice.params);
		if (!changed && server.intent === clusterChoice.intent && server.color === clusterColor) return false;
		clusterChoice = { active: clusterChoice.active, params: changed ? { ...server.params } : clusterChoice.params, intent: server.intent, color: server.color };
		saveClusterPrefs();
		return changed;
	}

	let controlsAsked = false;
	/** True while the first query waits for the controls, so that it uses the server values of the rule. */
	let startQueryWaits = false;

	function fetchControls() {
		if (controlsAsked) return;
		controlsAsked = true;
		loadControls()
			.then((c) => {
				clusterControls = c;
				const changed = syncClusterChoice(c);
				if (clustersOn && (changed || startQueryWaits)) runClusterQuery(clusterChoice.params);
			})
			.catch((err) => {
				// The next use of the sheet tries again. The stored values draw.
				controlsAsked = false;
				clusterNote = errorText(err);
				if (clustersOn && startQueryWaits) runClusterQuery(clusterChoice.params);
			})
			.finally(() => (startQueryWaits = false));
	}

	// The controls load at the page start when the layer is on, and on the first use of the cluster sheet.
	$effect(() => {
		if (clustersOpen && !untrack(() => clusterControls)) fetchControls();
	});
	onMount(() => {
		if (clustersOn) {
			// A custom rule has no server values. Its query does not wait.
			startQueryWaits = clusterChoice.active !== 'custom';
			if (!startQueryWaits) runClusterQuery(clusterChoice.params);
			fetchControls();
		}
		return () => {
			clusterQuery.cancel();
			clusterCtrl?.abort();
		};
	});

	// The listing filter by cluster needs the distances one time.
	$effect(() => {
		if (filters.near_live_m === null && filters.not_near_avoid_m === null) return;
		if (untrack(() => clusterDistances)) return;
		loadListingDistances()
			.then((d) => (clusterDistances = d))
			.catch((err) => (loadError = errorText(err)));
	});

	let selectedCluster = $derived.by(() => {
		const s = selection;
		if (s?.kind !== 'cluster') return null;
		const f = clusterData.features.find((x) => x.properties?.id === s.id);
		return f?.properties ? (f.properties as unknown as ClusterProps) : null;
	});
	let clusterRuleName = $derived.by(() => {
		const a = clusterChoice.active;
		if (a.startsWith('preset:')) return clusterControls?.presets.find((p) => p.key === a.slice(7))?.name ?? (a === 'preset:suggested' ? 'Suggested' : 'Your rule');
		return clusterControls?.rules.find((r) => `rule:${r.id}` === a)?.name ?? 'Custom rule';
	});

	// The layer sheet (the only place that turns a layer on) and the pills of the layers that are on.
	let groups = $derived(
		buildGroups({
			categories,
			prefs: placePrefs,
			listings: { on: visible.listings, count: counts.shown },
			campgrounds: { on: visible.campgrounds, count: campgrounds.features.length },
			events: { count: events.features.length },
			colors: categoryColor,
			clusters: { on: clustersOn, count: clusterData.features.length, color: clusterColor },
			heat: { enabled: heatConfig.enabled, on: heatOn },
			optional: optLayers.map((l) => ({ key: l.key, label: CHIP_LABELS[l.kind], on: optOn.includes(l.key) }))
		})
	);

	interface Pill {
		key: string;
		label: string;
		count: number | null;
		color?: string;
		changed?: number;
		title?: string;
	}

	let pills = $derived.by(() => {
		const out: Pill[] = [];
		if (visible.listings) out.push({ key: 'listings', label: 'Listings', count: counts.shown, changed });
		if (visible.campgrounds) out.push({ key: 'campgrounds', label: 'Campgrounds', count: campgrounds.features.length });
		if (placePrefs.events) out.push({ key: 'events', label: 'Events', count: events.features.length });
		for (const key of placePrefs.categories) {
			const c = categories.find((x) => x.key === key);
			const n = places.features.filter((f) => f.properties?.category === key).length;
			out.push({ key: `cat:${key}`, label: c ? chipLabel(c) : key, count: n, color: categoryColor(key), changed: placePrefs.hideClosed || placePrefs.showUnverified ? 1 : 0 });
		}
		if (clustersOn) out.push({ key: 'clusters', label: 'Clusters', count: clusterData.features.length, color: clusterColor });
		if (heatConfig.enabled && heatOn) out.push({ key: 'heat', label: 'Price heat', count: null });
		for (const l of optLayers) if (optOn.includes(l.key)) out.push({ key: `opt:${l.key}`, label: CHIP_LABELS[l.kind], count: null, title: l.name });
		return out;
	});
	let openInfo = $derived(pills.find((p) => p.key === openPill) ?? null);
	/** The badge of the Layers button: the layers that are on, apart from Listings (the Areas are no pill). */
	let layerCount = $derived(pills.filter((p) => p.key !== 'listings').length);

	/** The layer keys that are on, for the scope of AiR. */
	let layersOn = $derived(pills.map((p) => p.key));

	// S5: the map scope of AiR. It updates on each move (after the debounce), filter, layer or selection change.
	$effect(() => {
		const patch = buildScope({
				bounds: viewBounds,
				zoom: viewZoom,
				savedArea: savedArea ? { id: savedArea.id, name: savedArea.name, bounds: savedArea.bounds } : null,
				shown,
				listingsOn: visible.listings,
				layers: layersOn,
				filters: $state.snapshot(filters) as unknown as Record<string, unknown>,
			selection: $state.snapshot(selection) as Selection | null
		});
		// set() reads the current scope. untrack keeps this effect from a loop.
		untrack(() => mapScope.set(patch));
	});

	function setPlacePrefs(p: PlaceLayerPrefs) {
		placePrefs = p;
		writePrefs(p);
	}

	function toggleLayer(key: string) {
		if (key === 'listings' || key === 'campgrounds') toggle(key);
		else if (key === 'events') setPlacePrefs({ ...placePrefs, events: !placePrefs.events });
		else if (key === 'clusters') setClustersOn(!clustersOn);
		else if (key === 'heat') toggleHeat();
		else if (key.startsWith('opt:')) toggleOptional(key.slice(4));
		else if (key.startsWith('cat:')) {
			const cat = key.slice(4);
			const on = placePrefs.categories.includes(cat);
			setPlacePrefs({ ...placePrefs, categories: on ? placePrefs.categories.filter((c) => c !== cat) : [...placePrefs.categories, cat] });
		}
		if (openPill === key && !pills.some((p) => p.key === key)) openPill = null;
	}

	/** "Hide layer" in a pill popover. */
	function hideLayer(key: string) {
		openPill = null;
		toggleLayer(key);
	}

	function togglePill(key: string) {
		openPill = openPill === key ? null : key;
		if (openPill) layersOpen = false;
	}

	function setWindow(w: EventWindow) {
		eventWindow = w;
		setPlacePrefs({ ...placePrefs, preset: w.preset, from: w.from, to: w.to });
	}

	function categoryLabel(key: unknown): string {
		const c = categories.find((x) => x.key === key);
		return c?.label ?? (key === 'campground' ? 'Campground' : 'Place');
	}

	/** Use the stored feature, because the map turns nested values (for example the attribution list) into text. */
	/** A phone has no room for the File sheet next to a map part. The File closes. Its tile opens it again. */
	function makeRoom() {
		if (!fileOpen()) filesStore.close();
		else filesStore.expanded = false;
	}

	/** True when the open File holds the listing. */
	function inOpenFile(id: number): boolean {
		const open = filesStore.openId;
		return open !== null && (byListing.get(id) ?? []).includes(open);
	}

	function select(s: Selection | null) {
		// Owner, 2026-11-18: a tap on an empty part of the map closes the File window and the AiR chat.
		// A tap on a listing that is not in the open File closes the File too. Its listing panel opens as usual.
		// A listing of the open File opens left of the File, and the File stays.
		pickedArea = null;
		makeRoom();
		if (s === null) {
			airBubble.set(false);
			filesStore.close();
		} else if (s.kind === 'listing' && !inOpenFile(s.id)) filesStore.close();
		if (s?.kind !== 'place') {
			selection = s;
			return;
		}
		const id = s.id;
		const cat = String(s.properties.category ?? '');
		const pool = cat === 'campground' ? campgrounds : loadedPlaces[cat];
		const f = pool?.features.find((x) => Number(x.id ?? x.properties?.id) === id);
		selection = f?.properties ? { ...s, properties: { ...f.properties } } : s;
	}

	function onPlaceStatus(id: number, status: PlaceStatus) {
		const next: Record<string, FeatureCollection> = {};
		for (const [k, fc] of Object.entries(loadedPlaces)) next[k] = withStatus(fc, id, status);
		loadedPlaces = next;
		campgrounds = withStatus(campgrounds, id, status);
	}

	function onPlaceHidden(id: number, hidden: boolean) {
		const next: Record<string, FeatureCollection> = {};
		for (const [k, fc] of Object.entries(loadedPlaces)) next[k] = withHidden(fc, id, hidden);
		loadedPlaces = next;
		campgrounds = withHidden(campgrounds, id, hidden);
	}

	function toggle(key: 'listings' | 'campgrounds') {
		visible = { ...visible, [key]: !visible[key] };
		setLayerPrefs({ ...visible, heat: heatOn });
	}

	function toggleOptional(key: string) {
		optOn = optOn.includes(key) ? optOn.filter((k) => k !== key) : [...optOn, key];
		if (optInfo?.layer.key === key) optInfo = null;
		setOptionalPrefs(optOn);
	}

	function toggleHeat() {
		heatOn = !heatOn;
		heatError = '';
		setLayerPrefs({ ...visible, heat: heatOn });
	}

	/** The area that the search picked. Its card has "Add to Files". */
	let pickedArea = $state<{ id: number; name: string; detail: string } | null>(null);

	function onpick(hit: SearchHit) {
		pickedArea = null;
		if (hit.kind === 'file') {
			filesStore.open(hit.id);
			return;
		}
		makeRoom();
		if (hit.kind === 'area') {
			selection = null;
			pickedArea = { id: hit.id, name: hit.label, detail: hit.detail };
			if (hit.bounds) camera = { bounds: hit.bounds, nonce: Date.now() };
			else if (hit.center) camera = { center: hit.center, zoom: 12, nonce: Date.now() };
			return;
		}
		camera = { center: hit.center, zoom: 16, nonce: Date.now() };
		if (hit.kind === 'place') {
			if (hit.category === 'campground' && !visible.campgrounds) toggle('campgrounds');
			select({ kind: 'place', id: hit.id, properties: { category: hit.category }, point: hit.center });
			return;
		}
		selection = { kind: 'listing', id: hit.id };
	}
</script>

<svelte:head><title>Map · Scout Guide</title></svelte:head>

<svelte:window bind:innerWidth={winW} bind:innerHeight={winH} />

<div
	class="wrap"
	data-basemap={basemapKind ?? ''}
	data-pane={selection?.kind === 'listing' ? 'listing' : undefined}
	data-drive={following ? (driveWide(winW) ? 'wide' : 'phone') : undefined}
	data-resizing={widths.dragging ? 'true' : undefined}
	style:--ctrl-right={`${ctrlRight}px`}
	style:--drive-h={following ? `${driveHeight + 8}px` : '0px'}
	style:--files-w={desk ? `${filesWidth(winW, filesStore.shown, pull, widths.file)}px` : '0px'}
	style:--file-w={`${fileWidth(winW, widths.file)}px`}
	style:--listing-w={`${listingWidth(widths.listing)}px`}
	style:--file-right={`${TILE_PEEK + pull + FILE_GAP}px`}
	style:--peek={`${TILE_PEEK}px`}
>
	<MapView
		bind:this={mapView}
		listings={mapData}
		{campgrounds}
		{places}
		{events}
		eventsOn={placePrefs.events}
		clusters={clusterData}
		{clustersOn}
		{clusterColor}
		{visible}
		{areaOutline}
		peekText={{ category: categoryLabel, rule: clusterRuleName }}
		{drawing}
		ondrawn={(g) => ((drawing = false), (pendingArea = g), (layersOpen = true))}
		ondrawpoints={(n) => (drawPoints = n)}
		ondrawstate={(s) => (drawState = s)}
		{drawSnap}
		{onview}
		flavor={theme.effective}
		{basemapPref}
		{camera}
		onselect={select}
		onbasemap={(kind, text) => ((basemapKind = kind), (notice = text))}
		heat={heatMeasure}
		onheat={(legend, error) => ((heatLegend = legend), (heatError = error ?? ''))}
		optional={optLayers}
		optionalOn={optOn}
		onoptional={(info) => (optInfo = info)}
		selectedListing={selection?.kind === 'listing' ? selection.id : null}
		{pinned}
		{insets}
		instantInsets={widths.dragging}
		drive={driving ? driveView : null}
		driveState={driveMode.state}
		ondriveaction={(a) => driveMode[a]()}
	/>

	<!-- The map filter of AiR or AiF. The × shows the filters and the Area of the person again.
	     A desktop shows it next to the Filter button. A phone shows it under the bar, clear of the zoom buttons. -->
	{#snippet aiChip(f: AiMapFilter)}
		<div class="chip ai-chip" data-testid="ai-map-chip" title={`${f.persona} filters the map: ${f.label}`}>
			<span class="ai-text">{chipText(f)}</span>
			<button class="ai-x" data-testid="ai-map-clear" onclick={() => aiMapFilter.clear()} title="Show all listings again" aria-label="Show all listings again">×</button>
		</div>
	{/snippet}

	<div class="bar">
		<!-- Owner, 2026-11-18: Profile (layout) and Layers at the left, the Filter button and the search at the right.
		     The Areas, the layers that are on and their options are in the Layers popover. "Locate me" starts Drive. -->
		<div class="top">
			<div class="left">
				<button class="chip layers" aria-expanded={layersOpen} onclick={() => ((layersOpen = !layersOpen), (openPill = null))} data-testid="layers-chip" title="Layers and Areas">
					<span aria-hidden="true">≡</span> Layers
					{#if layerCount > 0}<span class="lcount" data-testid="layers-count" title="Layers that are on, apart from Listings">{layerCount}</span>{/if}
				</button>
			</div>
			<div class="row">
				{#if aiFilter && desk}{@render aiChip(aiFilter)}{/if}
				<button
					class="chip filter"
					class:on={filterCount > 0}
					aria-expanded={openPill === 'listings'}
					onclick={() => togglePill('listings')}
					data-testid="filter-button"
					title="Filter listings and Files"
				>
					<svg viewBox="0 0 16 16" width="15" height="15" aria-hidden="true"><path d="M2 3.5h12l-4.6 5.4v4.2l-2.8 1.4V8.9z" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round" /></svg>
					<span class="flabel">Filter</span>
					{#if filterCount > 0}<span class="fcount" data-testid="filter-count">{filterCount}</span>{/if}
				</button>
				<SearchBox {index} {onpick} />
			</div>
		</div>
		{#if aiFilter && !desk}
			<div class="ai-under">{@render aiChip(aiFilter)}</div>
		{/if}
		{#if openInfo && openInfo.key !== 'listings' && openInfo.key !== 'clusters'}
			{@const key = openInfo.key}
			<LayerPopover title={openInfo.count !== null ? `${openInfo.label} (${openInfo.count})` : openInfo.label} {key} onhide={() => hideLayer(key)} onclose={() => (openPill = null)}>
				{#if key === 'events'}
					<EventDates window={eventWindow} note={eventsNote} onwindow={setWindow} />
				{:else if key.startsWith('cat:')}
					<label class="switch">
						<input type="checkbox" checked={placePrefs.hideClosed} onchange={(e) => setPlacePrefs({ ...placePrefs, hideClosed: e.currentTarget.checked })} />
						Hide closed places
					</label>
					<label class="switch" title="Places with one source and a sign of a wrong point">
						<input type="checkbox" checked={placePrefs.showUnverified === true} onchange={(e) => setPlacePrefs({ ...placePrefs, showUnverified: e.currentTarget.checked })} />
						Show unverified places
					</label>
				{:else if key === 'heat'}
					<div class="seg" role="group" aria-label="Heat measure">
						<button class:on={heatKind === 'price'} aria-pressed={heatKind === 'price'} onclick={() => (heatKind = 'price')}>Price</button>
						<button class:on={heatKind === 'ppsf'} aria-pressed={heatKind === 'ppsf'} onclick={() => (heatKind = 'ppsf')}>$/sq ft</button>
					</div>
				{:else if openInfo.title}
					<p class="muted small">{openInfo.title}</p>
				{/if}
			</LayerPopover>
		{/if}
		{#if drawing}
			<DrawBar points={drawPoints} snap={drawSnap} crossing={drawState?.crossing} nearFirst={drawState?.nearFirst} onstraighten={(i) => mapView?.straightenDraw(i)} onsnap={(on) => (drawSnap = on)} onundo={() => mapView?.undoDraw()} onfinish={finishDraw} oncancel={() => ((drawing = false), (drawState = null))} />
		{/if}
	</div>

	<div class="notes">
		{#if notice}<p class="note" data-testid="basemap-notice">{notice}</p>{/if}
		{#if loadError}<p class="note error" role="alert">{loadError}</p>{/if}
		{#if heatMeasure}
			<HeatLegendView legend={heatLegend} measure={heatKind} onmeasure={(m) => (heatKind = m)} />
		{/if}
		{#if heatMeasure && heatError}<p class="note error" role="alert">{heatError}</p>{/if}
		{#if optInfo && optOn.includes(optInfo.layer.key)}
			<OptionalInfoCard info={optInfo} onclose={() => (optInfo = null)} />
		{/if}
	</div>

	{#if driving}
		<DriveMode
			listings={shown}
			ondrive={(v) => (driveView = v)}
			onselect={(id) => (selection = { kind: 'listing', id })}
			paused={!following}
			compact={selection !== null}
			bind:height={driveHeight}
		/>
	{/if}

	{#if openPill === 'listings'}
		<!-- One Filter panel: the listing filters, then the Files filter. -->
		{#snippet filesPart()}<FilesFilter />{/snippet}
		<FilterSheet {filters} shown={counts.shown} onchange={setFilters} onclose={() => (openPill = null)} onhide={visible.listings ? () => hideLayer('listings') : undefined} files={filesPart} />
	{/if}

	{#if layersOpen}
		<!-- The top of the Layers popover: the Saved Areas (with Draw), then a pill for each layer that is on. A pill opens
		     the options of its layer. -->
		{#snippet layerTop()}
			<SavedAreas
				areas={savedAreas}
				selectedId={savedAreaId}
				{viewBounds}
				pending={pendingArea}
				onareas={(list) => (savedAreas = list)}
				onselect={(a) => (aiMapFilter.clear(), selectArea(a))}
				ondraw={() => ((layersOpen = false), startDraw())}
				oncancelpending={() => (pendingArea = null)}
			/>
			{#if pills.length}
				<div class="pills" role="group" aria-label="Layers that are on" data-testid="pill-bar">
					{#each pills as p (p.key)}
						<LayerPill key={p.key} label={p.label} count={p.count} color={p.color} changed={p.changed} title={p.title} open={openPill === p.key} onclick={() => togglePill(p.key)} />
					{/each}
				</div>
			{/if}
		{/snippet}
		<LayerSheet {groups} ontoggle={toggleLayer} onclose={() => (layersOpen = false)} top={layerTop} />
	{/if}

	{#if clustersOpen}
		<Clusters
			controls={clusterControls}
			on={clustersOn}
			choice={clusterChoice}
			count={clusterData.features.length}
			note={clusterNote}
			ontoggle={setClustersOn}
			onchange={setClusterChoice}
			onrules={(rules) => clusterControls && (clusterControls = { ...clusterControls, rules })}
			onclose={() => (openPill = null)}
		/>
	{/if}

	{#if pickedArea && !selection}
		{#key pickedArea.id}
			<AreaCard areaId={pickedArea.id} name={pickedArea.name} detail={pickedArea.detail} onclose={() => (pickedArea = null)} />
		{/key}
	{/if}

	{#if selection?.kind === 'listing'}
		{#key selection.id}
			<ListingPanel
				listingId={selection.id}
				startTab={page.url.searchParams.get('listing') === String(selection.id) && page.url.searchParams.get('tab') === 'research' ? 'research' : 'details'}
				onclose={() => (selection = null)}
			/>
		{/key}
		{#if desk}
			<!-- The inner edge of the listing panel. The panel scrolls, so the handle sits next to it, not in it. -->
			<div class="listing-edge">
				<ResizeEdge edge="left" width={listingWidth(widths.listing)} min={LISTING_W} max={LISTING_MAX} onwidth={(px) => widths.set('listing', px)} label="Resize the listing panel" />
			</div>
		{/if}
	{:else if selection?.kind === 'stack'}
		<StackList ids={selection.ids} listings={mapData} onpick={(id) => (selection = { kind: 'listing', id })} onclose={() => (selection = null)} />
	{:else if selection?.kind === 'place'}
		{#key selection.id}
			<PlaceCard
				placeId={selection.id}
				properties={selection.properties}
				point={selection.point}
				categoryLabel={categoryLabel(selection.properties.category)}
				onclose={() => (selection = null)}
				onstatus={onPlaceStatus}
				onhidden={onPlaceHidden}
			/>
		{/key}
	{:else if selection?.kind === 'cluster' && selectedCluster}
		{#key selection.id}
			<ClusterCard cluster={selectedCluster} ruleName={clusterRuleName} color={clusterColor} onclose={() => (selection = null)} />
		{/key}
	{:else if selection?.kind === 'events'}
		<!-- A new tap makes a new card. The card does not keep the event that the user picked before. -->
		{#key selection.pins}
			<EventCard pins={eventPins(selection.pins)} onclose={() => (selection = null)} />
		{/key}
	{:else if selection?.kind === 'campground'}
		<DetailPanel {selection} onclose={() => (selection = null)} />
	{/if}

	<!-- The File tiles at the right edge, and the open File in a floating window next to them. -->
	<FileStack />
	{#if filesStore.shown && filesStore.openId !== null}
		{#key filesStore.openId}
			<FileView
				id={filesStore.openId}
				mode={filesStore.expanded ? 'wide' : 'panel'}
				onclose={() => filesStore.close()}
				onexpand={() => (filesStore.expanded = !filesStore.expanded)}
				resize={desk ? { width: fileWidth(winW, widths.file), min: fileMin(winW), max: fileMax(winW), onwidth: (px) => widths.set('file', px) } : undefined}
			/>
		{/key}
	{/if}

	<AirBubble />
</div>

<style>
	.wrap {
		position: absolute;
		inset: 0;
		/* clip, not hidden: a focused tile at the edge must not scroll the map sideways. */
		overflow: clip;
	}
	/* Owner, 2026-11-18: Drive on a phone opens the listing panel full screen, above the bar. The side strips hide
	   under it (lib/drive/DriveMode.svelte). */
	.wrap[data-drive='phone'] :global(aside[data-testid='listing-panel']) {
		z-index: 18;
		top: calc(8px + var(--safe-top));
		max-height: none;
	}
	/* The bar and its drop-down lists stay above the floating panels (the listing panel is 15). */
	.bar {
		position: absolute;
		z-index: 16;
		top: calc(8px + var(--safe-top));
		left: 8px;
		right: 8px;
		display: flex;
		flex-direction: column;
		align-items: flex-start;
		gap: 6px;
		pointer-events: none;
	}
	.bar > :global(*) {
		pointer-events: auto;
	}
	/* One top row: Profile (layout) and Layers at the left. Filter and search at the right. */
	.top {
		display: flex;
		gap: 8px;
		align-items: flex-start;
		width: 100%;
		padding-left: calc(46px + var(--safe-left));
		pointer-events: none;
	}
	.left {
		flex: 1 1 auto;
		min-width: 0;
		display: flex;
		gap: 8px;
		align-items: flex-start;
		pointer-events: none;
	}
	.left > :global(*) {
		pointer-events: auto;
	}
	.row {
		flex: 0 1 auto;
		min-width: 0;
		display: flex;
		gap: 8px;
		align-items: flex-start;
		pointer-events: none;
	}
	.row > :global(*) {
		pointer-events: auto;
	}
	.row > :global(.search) {
		flex: 0 1 300px;
		width: 300px;
	}
	/* The pills of the layers that are on, at the top of the Layers popover. */
	.pills {
		display: flex;
		gap: 6px;
		flex-wrap: wrap;
	}
	.layers,
	.filter {
		display: inline-flex;
		align-items: center;
		gap: 6px;
		padding: 0 12px;
	}
	.lcount,
	.fcount {
		min-width: 18px;
		height: 18px;
		padding: 0 5px;
		border-radius: 9px;
		background: var(--accent);
		color: var(--accent-text);
		font-size: 0.72rem;
		font-weight: 700;
		line-height: 18px;
		text-align: center;
	}
	/*
	 * The map controls stay in the free part of the map (--ctrl-right: the right inset of the camera padding plus a
	 * margin). They slide with the panels: the same 700 ms ease-out curve (lib/map/camera.ts, MOVE_MS and moveEase).
	 */
	.wrap :global(.maplibregl-map .maplibregl-ctrl-top-right) {
		right: var(--ctrl-right, 12px);
		transition: right 700ms cubic-bezier(0.33, 1, 0.68, 1);
	}
	.wrap :global(.maplibregl-map .maplibregl-ctrl-top-right .maplibregl-ctrl) {
		margin-right: 0;
	}
	.wrap[data-resizing] :global(.maplibregl-map .maplibregl-ctrl-top-right) {
		transition: none;
	}
	@media (prefers-reduced-motion: reduce) {
		.wrap :global(.maplibregl-map .maplibregl-ctrl-top-right) {
			transition: none;
		}
	}
	/* Phone: the same one row. The Filter button shows its icon only. */
	@media (max-width: 799px) {
		.left {
			flex: none;
		}
		.row {
			flex: 1 1 auto;
		}
		.row > :global(.search) {
			flex: 1 1 100px;
			width: auto;
		}
		.flabel {
			display: none;
		}
		.wrap :global(.maplibregl-map .maplibregl-ctrl-top-right) {
			top: calc(var(--safe-top) + 64px);
		}
	}
	.chip {
		box-shadow: var(--shadow);
		border-radius: 999px;
		padding: 0 14px;
		font-size: 0.9rem;
		flex: none;
		white-space: nowrap;
	}
	.chip.on {
		border-color: var(--accent);
		color: var(--accent);
		font-weight: 600;
	}
	/* The AI map filter chip: next to the Filter button. On a phone under the bar at the left, clear of the zoom buttons. */
	.ai-chip {
		flex: 0 1 auto;
		display: inline-flex;
		align-items: center;
		gap: 4px;
		min-width: 0;
		max-width: 320px;
		min-height: var(--touch);
		padding: 0 4px 0 12px;
		border: 1px solid var(--accent);
		background: var(--surface);
		color: var(--accent);
		font-weight: 600;
	}
	.ai-text {
		min-width: 0;
		overflow: hidden;
		text-overflow: ellipsis;
	}
	.ai-x {
		flex: none;
		min-width: 28px;
		min-height: 28px;
		padding: 0;
		border: none;
		border-radius: 50%;
		background: transparent;
		color: inherit;
		font-size: 1.1rem;
		line-height: 1;
	}
	.ai-x:hover,
	.ai-x:focus-visible {
		background: var(--surface-2);
	}
	.ai-under {
		display: flex;
		max-width: calc(100% - 56px);
	}
	.ai-under .ai-chip {
		max-width: 100%;
		min-height: 34px;
	}
	.seg {
		display: inline-flex;
		background: var(--surface-2);
		border-radius: var(--radius);
		padding: 2px;
	}
	.seg button {
		border: none;
		background: none;
		padding: 0 12px;
	}
	.seg button.on {
		background: var(--accent);
		color: var(--accent-text);
	}
	.switch {
		display: flex;
		align-items: center;
		gap: 8px;
		min-height: var(--touch);
	}
	.switch input {
		width: 22px;
		height: 22px;
	}
	.notes {
		position: absolute;
		z-index: 9;
		left: 84px;
		bottom: 28px;
		right: calc(var(--peek) + 8px);
		display: flex;
		flex-direction: column;
		gap: 6px;
		pointer-events: none;
	}
	.notes p {
		margin: 0;
		align-self: flex-start;
		box-shadow: var(--shadow);
	}
	.small {
		font-size: 0.8rem;
	}
	@media (max-width: 799px) {
		.notes {
			left: 8px;
			right: 8px;
			bottom: calc(132px + var(--safe-bottom));
		}
	}
	/* The drag handle of the listing panel: on its left edge (the panel width is --listing-w). */
	.listing-edge {
		position: absolute;
		z-index: 16;
		top: calc(64px + var(--safe-top));
		bottom: calc(16px + var(--drive-h, 0px));
		right: calc(8px + var(--files-w, 0px) + var(--listing-w, 380px) - 5px);
		width: 10px;
	}
</style>
