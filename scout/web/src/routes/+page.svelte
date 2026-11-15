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
	let shown = $derived(applyFilters(listings, filters, { areaIds: areaSet, dismissed: listingMarks.dismissed, today: isoDate(new Date()) }));
	let mapData = $derived(prepareListings(shown, listingMarks.favorites));
	let counts = $derived(listingCounts(shown));
	let hidden = $derived(hiddenByDefault(listings));
	let index = $derived(buildIndex(listings, areas));
	let changed = $derived(changedCount(filters));
	// MOB-01: "Drive with me". The mode uses the filtered listings that the map shows.
	let driving = $state(false);

	// OPT-HEAT: optional price heat layer. The chip shows only when the server switch is on.
	let heatConfig = $state<HeatConfig>(HEAT_OFF);
	let heatOn = $state(saved.heat === true);
	let heatKind = $state<HeatMeasure>('price');
	let heatLegend = $state<HeatLegend | null>(null);
	let heatError = $state('');
	let heatMeasure = $derived<HeatMeasure | null>(heatConfig.enabled && heatOn ? heatKind : null);

	onMount(() => {
		syncPush().catch(() => {
			// The next app start tries again. Settings > Devices and push shows the state.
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
		api<FeatureCollection>(PLAN_NOTES_URL, { signal: signal })
			.then((n) => {
				planNotes = n;
				if (focusNote !== null) selectNote(focusNote);
			})
			.catch((err) => {
				if (!signal.aborted) loadError = errorText(err);
			});
		loadHeatConfig(signal).then((c) => (heatConfig = c));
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

	function toggle(key: 'listings' | 'campgrounds' | 'planNotes') {
		visible = { ...visible, [key]: !visible[key] };
		setLayerPrefs({ ...visible, heat: heatOn });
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

<div class="wrap" data-basemap={basemapKind ?? ''}>
	<MapView
		listings={mapData}
		{campgrounds}
		{planNotes}
		{visible}
		flavor={theme.effective}
		{basemapPref}
		{camera}
		onselect={(s) => (selection = s)}
		onbasemap={(kind, text) => ((basemapKind = kind), (notice = text))}
		heat={heatMeasure}
		onheat={(legend, error) => ((heatLegend = legend), (heatError = error ?? ''))}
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
			<button class="chip" class:on={driving} aria-pressed={driving} onclick={() => (driving = !driving)} data-testid="drive-chip">Drive</button>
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
	</div>

	{#if driving}
		<DriveMode
			listings={shown}
			oncamera={(c) => (camera = { center: c, zoom: 16, nonce: Date.now() })}
			onselect={(id) => (selection = { kind: 'listing', id })}
			onstop={() => (driving = false)}
		/>
	{/if}

	{#if sheetOpen}
		<FilterSheet {filters} {areas} shown={counts.shown} onchange={setFilters} onclose={() => (sheetOpen = false)} />
	{/if}

	{#if selection?.kind === 'listing'}
		{#key selection.id}
			<ListingPanel listingId={selection.id} onclose={() => (selection = null)} />
		{/key}
	{:else if selection?.kind === 'stack'}
		<StackList ids={selection.ids} listings={mapData} onpick={(id) => (selection = { kind: 'listing', id })} onclose={() => (selection = null)} />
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
