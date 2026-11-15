<!--
	Map (start view): region switch, map search, layer chips, filter sheet, map, listing panel (PLAN.md section 9.2).
	The listing filters apply in the browser (lib/listing/filters.ts). The search uses local data only.
	A link /?listing=<id> opens one listing (the Feed uses it).
	DL-01: the deep links of section 7.5 open this page with ?c=, ?layers= and ?sel=<type>:<id>
	(lib/links/deeplink.ts). sel=place:<id> selects a campground. sel=area:<slug> fits the map to the area.
-->
<script lang="ts">
	import { page } from '$app/state';
	import { onMount, untrack } from 'svelte';
	import { api, errorText } from '../lib/api';
	import DetailPanel from '../lib/components/DetailPanel.svelte';
	import DriveMode from '../lib/drive/DriveMode.svelte';
	import FilterSheet from '../lib/listing/FilterSheet.svelte';
	import { applyFilters, changedCount, hiddenByDefault, isoDate, loadFilters, saveFilters, type ListingFilters } from '../lib/listing/filters';
	import ListingPanel from '../lib/listing/ListingPanel.svelte';
	import { listingMarks } from '../lib/listing/marks.svelte';
	import StackList from '../lib/listing/StackList.svelte';
	import type { BasemapKind } from '../lib/map/basemap';
	import { LEGACY_NOTE, REGIONS, type Region } from '../lib/map/config';
	import { EMPTY, listingCounts, type FeatureCollection } from '../lib/map/layers';
	import { prepareListings } from '../lib/map/layers/listings';
	import MapView from '../lib/map/MapView.svelte';
	import HeatLegendView from '../lib/map/HeatLegend.svelte';
	import { HEAT_OFF, loadHeatConfig, type HeatConfig, type HeatLegend, type HeatMeasure } from '../lib/map/heat';
	import OptionalInfoCard from '../lib/map/OptionalInfo.svelte';
	import {
		CHIP_LABELS,
		getOptionalPrefs,
		loadOptionalLayers,
		setOptionalPrefs,
		type OptionalInfo,
		type OptionalLayer
	} from '../lib/map/optional';
	import type { CameraRequest, Selection } from '../lib/map/types';
	import type { PinProps } from '../lib/plan/types';
	import { PLAN_NOTES_URL } from '../lib/map/layers/planNotes';
	import { parseMapFocus } from '../lib/plan/api';
	import { parseLayers, parseSel } from '../lib/links/deeplink';
	import { getBasemapPref, getLayerPrefs, setLayerPrefs } from '../lib/prefs';
	import { buildIndex, type Area, type SearchHit } from '../lib/search/search';
	import { syncPush } from '../lib/push/push';
	import SearchBox from '../lib/search/SearchBox.svelte';
	import { theme } from '../lib/theme.svelte';
	// UI-02: place, event and campground layers, the layer chips by group, the place and event cards.
	import { buildGroups, placeLayersOn, readPrefs, windowOf, writePrefs, type PlaceLayerPrefs } from '../lib/map/layers/groups';
	import LayerSheet from '../lib/map/layers/LayerSheet.svelte';
	import { categoryColor, mergePlaces, withStatus } from '../lib/map/layers/places';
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
	let planNotes = $state<FeatureCollection>(EMPTY);
	// DL-01: a link turns on its layers for this view only. The saved layer choice does not change.
	const linkSel = parseSel(page.url.searchParams.get('sel'));
	const linkLayers = parseLayers(page.url.searchParams.get('layers'));
	let visible = $state({
		listings: saved.listings !== false || linkLayers.includes('listings'),
		campgrounds: saved.campgrounds !== false || linkLayers.includes('campgrounds'),
		planNotes: saved.planNotes !== false || linkLayers.includes('planNotes')
	});
	let selection = $state<Selection | null>(null);
	let camera = $state<CameraRequest | null>(null);
	let region = $state<Region['id']>('utah');
	let notice = $state<string | null>(null);
	let basemapKind = $state<BasemapKind | null>(null);
	let loadError = $state('');
	let filters = $state<ListingFilters>(loadFilters());
	let sheetOpen = $state(false);
	let areaIds = $state<Record<number, number[]>>({});
	const basemapPref = getBasemapPref();

	/** Ids inside the selected areas. Null when the filter has no area. An area still loading adds no id. */
	let areaSet = $derived.by(() => {
		if (!filters.area_ids.length) return null;
		return new Set(filters.area_ids.flatMap((a) => areaIds[a] ?? []));
	});
	let clusterDistances = $state<ListingDistances | null>(null);
	let shown = $derived(
		applyFilters(listings, filters, { areaIds: areaSet, dismissed: listingMarks.dismissed, today: isoDate(new Date()), clusterDistances })
	);
	let mapData = $derived(prepareListings(shown, listingMarks.favorites));
	let counts = $derived(listingCounts(shown));
	let hidden = $derived(hiddenByDefault(listings));
	let index = $derived(buildIndex(listings, areas));
	let changed = $derived(changedCount(filters));
	// MOB-01: "Drive with me". The mode uses the filtered listings that the map shows.
	let driving = $state(false);
	// The height of the Drive overlay. An open panel stays above the overlay (CSS variable --drive-h).
	let driveHeight = $state(0);

	// OPT-HEAT: optional price heat layer. The chip shows only when the server switch is on.
	let heatConfig = $state<HeatConfig>(HEAT_OFF);
	let heatOn = $state(saved.heat === true);
	let heatKind = $state<HeatMeasure>('price');
	let heatLegend = $state<HeatLegend | null>(null);
	let heatError = $state('');
	let heatMeasure = $derived<HeatMeasure | null>(heatConfig.enabled && heatOn ? heatKind : null);

	// OPT-LAYERS: optional crime, air quality and weather layers. A chip shows only for a layer that is on at the server.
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

	let places = $derived(mergePlaces(loadedPlaces, placePrefs.categories, placePrefs.hideClosed));
	let groups = $derived(
		buildGroups({
			categories,
			prefs: placePrefs,
			listings: { on: visible.listings, count: counts.shown },
			campgrounds: { on: visible.campgrounds, count: campgrounds.features.length },
			events: { count: events.features.length },
			colors: categoryColor
		})
	);
	let layersOnCount = $derived(placeLayersOn(placePrefs));

	onMount(() => {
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
		// CH-9: the "Plan notes" layer loads on its own, so a failure does not stop the other layers.
		api<FeatureCollection>(PLAN_NOTES_URL, { signal })
			.then((n) => {
				planNotes = n;
				if (focusNote !== null) selectNote(focusNote);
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
		listingMarks.load(signal).catch(() => {
			// The map then shows no favorite color and hides no "not for us" row.
		});
		const fromLink = Number(page.url.searchParams.get('listing'));
		if (Number.isInteger(fromLink) && fromLink > 0) selection = { kind: 'listing', id: fromLink };
		return () => ctrl.abort();
	});

	// Fly to a listing that a link opened, after the data arrives.
	let flewTo: number | null = null;
	$effect(() => {
		const s = selection;
		const data = listings;
		if (s?.kind !== 'listing' || flewTo === s.id || !data.features.length) return;
		const f = data.features.find((x) => Number(x.id ?? x.properties?.id) === s.id);
		const c = f?.geometry?.type === 'Point' ? (f.geometry.coordinates as [number, number]) : null;
		if (c && page.url.searchParams.get('listing') === String(s.id)) {
			flewTo = s.id;
			untrack(() => (camera = { center: c, zoom: 15, nonce: Date.now() }));
		}
	});

	// Load the listing ids of each selected area one time.
	$effect(() => {
		for (const id of filters.area_ids) {
			if (untrack(() => id in areaIds)) continue;
			areaIds = { ...untrack(() => areaIds), [id]: [] };
			api<{ ids: number[] }>(`/api/areas/${id}/listing-ids`)
				.then((r) => (areaIds = { ...areaIds, [id]: r.ids }))
				.catch((err) => (loadError = errorText(err)));
		}
	});

	function setFilters(f: ListingFilters) {
		filters = f;
		saveFilters(f);
	}

	// A map link (section 7.5 form ?c=<lat>,<lon>,<zoom>&sel=note:<id>) sets the start view and opens a note.
	const focus = parseMapFocus(page.url);
	const focusNote = focus?.noteId ?? null;
	if (focus) {
		camera = { center: focus.center, zoom: focus.zoom, nonce: Date.now() };
		if (focusNote !== null) showPlanNotes();
	}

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

	function showPlanNotes() {
		visible = { ...visible, planNotes: true };
	}

	function selectNote(id: number) {
		const f = planNotes.features.find((x) => x.properties?.note_id === id);
		if (f?.properties) selection = { kind: 'plan_notes', notes: [f.properties as unknown as PinProps] };
	}

	// UI-02: the category list for the chips. A failure leaves the place groups empty, with no alert.
	onMount(() => {
		const ctrl = new AbortController();
		loadCategories(ctrl.signal)
			.then((r) => (categories = r.categories))
			.catch(() => {
				// The layer sheet then shows "No place data yet".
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
	let clustersOpen = $state(false);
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
			clusterQuery.push(clusterChoice.params);
		} else {
			clusterQuery.cancel();
			clusterCtrl?.abort();
			if (selection?.kind === 'cluster') selection = null;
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

	function setPlacePrefs(p: PlaceLayerPrefs) {
		placePrefs = p;
		writePrefs(p);
	}

	function toggleLayer(key: string) {
		if (key === 'listings' || key === 'campgrounds') return toggle(key);
		if (key === 'events') return setPlacePrefs({ ...placePrefs, events: !placePrefs.events });
		if (!key.startsWith('cat:')) return;
		const cat = key.slice(4);
		const on = placePrefs.categories.includes(cat);
		setPlacePrefs({ ...placePrefs, categories: on ? placePrefs.categories.filter((c) => c !== cat) : [...placePrefs.categories, cat] });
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
	function select(s: Selection | null) {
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

	function toggle(key: 'listings' | 'campgrounds' | 'planNotes') {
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

	function goRegion(r: Region) {
		region = r.id;
		camera = { center: r.center, zoom: r.zoom, nonce: Date.now() };
	}

	function onpick(hit: SearchHit) {
		if (hit.kind === 'area') {
			if (hit.bounds) camera = { bounds: hit.bounds, nonce: Date.now() };
			else if (hit.center) camera = { center: hit.center, zoom: 12, nonce: Date.now() };
			return;
		}
		camera = { center: hit.center, zoom: 16, nonce: Date.now() };
		selection = { kind: 'listing', id: hit.id };
	}
</script>

<svelte:head><title>Map · Scout Guide</title></svelte:head>

<div class="wrap" data-basemap={basemapKind ?? ''} style:--drive-h={driving ? `${driveHeight + 8}px` : '0px'}>
	<MapView
		listings={mapData}
		{campgrounds}
		{places}
		{events}
		eventsOn={placePrefs.events}
		clusters={clusterData}
		{clustersOn}
		{clusterColor}
		{planNotes}
		{visible}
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
	/>

	<div class="bar">
		<div class="row">
			<div class="seg" role="group" aria-label="Region">
				{#each REGIONS as r (r.id)}
					<button class:on={region === r.id} aria-pressed={region === r.id} onclick={() => goRegion(r)}>{r.label}</button>
				{/each}
			</div>
			<SearchBox {index} {onpick} />
		</div>
		<div class="chips" role="group" aria-label="Layers">
			<button class="chip" class:on={visible.listings} aria-pressed={visible.listings} onclick={() => toggle('listings')}>
				Listings ({counts.shown})
			</button>
			<button class="chip" class:on={changed > 0} aria-expanded={sheetOpen} onclick={() => (sheetOpen = !sheetOpen)} data-testid="filters-chip">
				Filters{changed ? ` (${changed})` : ''}
			</button>
			<button class="chip" class:on={visible.campgrounds} aria-pressed={visible.campgrounds} onclick={() => toggle('campgrounds')}>
				Campgrounds ({campgrounds.features.length})
			</button>
			<button class="chip" class:on={visible.planNotes} aria-pressed={visible.planNotes} onclick={() => toggle('planNotes')} data-testid="chip-plan-notes">
				Plan notes ({planNotes.features.length})
			</button>
			{#if heatConfig.enabled}
				<button class="chip" class:on={heatOn} aria-pressed={heatOn} onclick={toggleHeat} data-testid="heat-chip">
					Price heat
				</button>
			{/if}
			{#each optLayers as l (l.key)}
				<button class="chip" class:on={optOn.includes(l.key)} aria-pressed={optOn.includes(l.key)} title={l.name} onclick={() => toggleOptional(l.key)} data-testid={`optional-chip-${l.key}`}>
					{CHIP_LABELS[l.kind]}
				</button>
			{/each}
			<button class="chip" class:on={driving} aria-pressed={driving} onclick={() => (driving = !driving)} data-testid="drive-chip">Drive</button>
			<button class="chip" class:on={layersOnCount > 0} aria-expanded={layersOpen} onclick={() => (layersOpen = !layersOpen)} data-testid="layers-chip">
				Layers{layersOnCount ? ` (${layersOnCount})` : ''}
			</button>
			<button class="chip" class:on={clustersOn} aria-expanded={clustersOpen} onclick={() => (clustersOpen = !clustersOpen)} data-testid="clusters-chip">
				Clusters{clustersOn ? ` (${clusterData.features.length})` : ''}
			</button>
		</div>
	</div>

	<div class="notes">
		{#if counts.legacy > 0 && visible.listings}
			<p class="note" data-testid="legacy-banner">Listings: {LEGACY_NOTE}</p>
		{/if}
		{#if visible.listings && (hidden.outOfBand || hidden.builderPlans) && !(filters.include_out_of_band && filters.include_builder_plans)}
			<p class="note small" data-testid="hidden-note">
				Hidden by default: {[!filters.include_builder_plans && hidden.builderPlans ? `${hidden.builderPlans} builder plans` : '', !filters.include_out_of_band && hidden.outOfBand ? `${hidden.outOfBand} outside the price band` : ''].filter(Boolean).join(', ')}
			</p>
		{/if}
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
			oncamera={(c) => (camera = { center: c, zoom: 16, nonce: Date.now() })}
			onselect={(id) => (selection = { kind: 'listing', id })}
			onstop={() => (driving = false)}
			compact={selection !== null}
			bind:height={driveHeight}
		/>
	{/if}

	{#if sheetOpen}
		<FilterSheet {filters} {areas} shown={counts.shown} onchange={setFilters} onclose={() => (sheetOpen = false)} />
	{/if}

	{#if layersOpen}
		<LayerSheet
			{groups}
			window={eventWindow}
			hideClosed={placePrefs.hideClosed}
			{eventsNote}
			ontoggle={toggleLayer}
			onwindow={setWindow}
			onhideclosed={(v) => setPlacePrefs({ ...placePrefs, hideClosed: v })}
			onclose={() => (layersOpen = false)}
		/>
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
			onclose={() => (clustersOpen = false)}
		/>
	{/if}

	{#if selection?.kind === 'listing'}
		{#key selection.id}
			<ListingPanel
				listingId={selection.id}
				startTab={page.url.searchParams.get('listing') === String(selection.id) && page.url.searchParams.get('tab') === 'research' ? 'research' : 'details'}
				onclose={() => (selection = null)}
			/>
		{/key}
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
	{:else if selection?.kind === 'campground' || selection?.kind === 'plan_notes'}
		<!-- CH-9: DetailPanel shows a campground and the notes of a Plan notes pin. -->
		<DetailPanel {selection} onclose={() => (selection = null)} />
	{/if}
</div>

<style>
	.wrap {
		position: absolute;
		inset: 0;
		overflow: hidden;
	}
	.bar {
		position: absolute;
		z-index: 10;
		top: calc(8px + var(--safe-top));
		left: 8px;
		right: 8px;
		display: flex;
		flex-direction: column;
		gap: 6px;
		pointer-events: none;
	}
	.bar > * {
		pointer-events: auto;
	}
	.row {
		display: flex;
		gap: 8px;
		align-items: flex-start;
		pointer-events: none;
	}
	.row > :global(*) {
		pointer-events: auto;
	}
	.seg,
	.chips {
		display: flex;
		gap: 6px;
		flex-wrap: wrap;
	}
	.chips {
		align-self: flex-start;
		pointer-events: none;
		/* Keep the chips clear of the zoom buttons at the right edge (UI-02 added the Layers chip). */
		margin-right: 48px;
	}
	.chips > * {
		pointer-events: auto;
	}
	.seg {
		background: var(--surface);
		border-radius: var(--radius);
		box-shadow: var(--shadow);
		padding: 2px;
		flex: none;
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
	.chip {
		box-shadow: var(--shadow);
		border-radius: 999px;
		padding: 0 14px;
		font-size: 0.9rem;
	}
	.chip.on {
		border-color: var(--accent);
		color: var(--accent);
		font-weight: 600;
	}
	.notes {
		position: absolute;
		z-index: 9;
		left: 8px;
		bottom: 28px;
		right: 56px;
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
</style>
