<!-- Map (start view): region switch, layer chips, map, detail panel (PLAN.md section 9.2). -->
<script lang="ts">
	import { onMount } from 'svelte';
	import { api, errorText } from '../lib/api';
	import DetailPanel from '../lib/components/DetailPanel.svelte';
	import type { BasemapKind } from '../lib/map/basemap';
	import { LEGACY_NOTE, REGIONS, type Region } from '../lib/map/config';
	import { EMPTY, listingCounts, type FeatureCollection } from '../lib/map/layers';
	import MapView from '../lib/map/MapView.svelte';
	import type { CameraRequest, Selection } from '../lib/map/types';
	import { getBasemapPref, getLayerPrefs, setLayerPrefs } from '../lib/prefs';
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

	let listings = $state<FeatureCollection>(EMPTY);
	let campgrounds = $state<FeatureCollection>(EMPTY);
	const saved = getLayerPrefs();
	let visible = $state({ listings: saved.listings !== false, campgrounds: saved.campgrounds !== false });
	let selection = $state<Selection | null>(null);
	let camera = $state<CameraRequest | null>(null);
	let region = $state<Region['id']>('utah');
	let notice = $state<string | null>(null);
	let basemapKind = $state<BasemapKind | null>(null);
	let loadError = $state('');
	const basemapPref = getBasemapPref();

	let counts = $derived(listingCounts(listings));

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
		const ctrl = new AbortController();
		Promise.all([
			api<FeatureCollection>('/api/listings.geojson', { signal: ctrl.signal }),
			api<FeatureCollection>('/api/places.geojson?category=campground', { signal: ctrl.signal })
		])
			.then(([l, c]) => {
				listings = l;
				campgrounds = c;
			})
			.catch((err) => {
				if (!ctrl.signal.aborted) loadError = errorText(err);
			});
		return () => ctrl.abort();
	});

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

	function toggle(key: 'listings' | 'campgrounds') {
		visible = { ...visible, [key]: !visible[key] };
		setLayerPrefs(visible);
	}

	function goRegion(r: Region) {
		region = r.id;
		camera = { center: r.center, zoom: r.zoom, nonce: Date.now() };
	}
</script>

<svelte:head><title>Map · Scout Guide</title></svelte:head>

<div class="wrap" data-basemap={basemapKind ?? ''}>
	<MapView
		{listings}
		{campgrounds}
		{places}
		{events}
		eventsOn={placePrefs.events}
		{visible}
		flavor={theme.effective}
		{basemapPref}
		{camera}
		onselect={select}
		onbasemap={(kind, text) => ((basemapKind = kind), (notice = text))}
	/>

	<div class="bar">
		<div class="seg" role="group" aria-label="Region">
			{#each REGIONS as r (r.id)}
				<button class:on={region === r.id} aria-pressed={region === r.id} onclick={() => goRegion(r)}>{r.label}</button>
			{/each}
		</div>
		<div class="chips" role="group" aria-label="Layers">
			<button class="chip" class:on={visible.listings} aria-pressed={visible.listings} onclick={() => toggle('listings')}>
				Listings ({counts.shown})
			</button>
			<button class="chip" class:on={visible.campgrounds} aria-pressed={visible.campgrounds} onclick={() => toggle('campgrounds')}>
				Campgrounds ({campgrounds.features.length})
			</button>
			<button class="chip" class:on={layersOnCount > 0} aria-expanded={layersOpen} onclick={() => (layersOpen = !layersOpen)} data-testid="layers-chip">
				Layers{layersOnCount ? ` (${layersOnCount})` : ''}
			</button>
		</div>
	</div>

	<div class="notes">
		{#if counts.legacy > 0 && visible.listings}
			<p class="note" data-testid="legacy-banner">Listings: {LEGACY_NOTE}</p>
		{/if}
		{#if notice}<p class="note" data-testid="basemap-notice">{notice}</p>{/if}
		{#if loadError}<p class="note error" role="alert">{loadError}</p>{/if}
	</div>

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

	{#if selection?.kind === 'place'}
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
	{:else if selection?.kind === 'events'}
		<EventCard pins={eventPins(selection.pins)} onclose={() => (selection = null)} />
	{:else if selection}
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
		flex-wrap: wrap;
		gap: 8px;
		pointer-events: none;
	}
	.bar > * {
		pointer-events: auto;
	}
	.seg,
	.chips {
		display: flex;
		gap: 6px;
		flex-wrap: wrap;
	}
	.chips {
		/* Keep the chips clear of the zoom buttons at the right edge (UI-02 added the Layers chip). */
		margin-right: 48px;
	}
	.seg {
		background: var(--surface);
		border-radius: var(--radius);
		box-shadow: var(--shadow);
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
</style>
