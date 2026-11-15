<!-- Map (start view): region switch, layer chips, map, detail panel (PLAN.md section 9.2). -->
<script lang="ts">
	import { onMount } from 'svelte';
	import { page } from '$app/state';
	import { api, errorText } from '../lib/api';
	import DetailPanel from '../lib/components/DetailPanel.svelte';
	import type { BasemapKind } from '../lib/map/basemap';
	import { LEGACY_NOTE, REGIONS, type Region } from '../lib/map/config';
	import { EMPTY, listingCounts, type FeatureCollection } from '../lib/map/layers';
	import MapView from '../lib/map/MapView.svelte';
	import type { CameraRequest, Selection } from '../lib/map/types';
	import type { PinProps } from '../lib/plan/types';
	import { PLAN_NOTES_URL } from '../lib/map/layers/planNotes';
	import { parseMapFocus } from '../lib/plan/api';
	import { getBasemapPref, getLayerPrefs, setLayerPrefs } from '../lib/prefs';
	import { theme } from '../lib/theme.svelte';

	let listings = $state<FeatureCollection>(EMPTY);
	let campgrounds = $state<FeatureCollection>(EMPTY);
	const saved = getLayerPrefs();
	let planNotes = $state<FeatureCollection>(EMPTY);
	let visible = $state({
		listings: saved.listings !== false,
		campgrounds: saved.campgrounds !== false,
		planNotes: saved.planNotes !== false
	});
	let selection = $state<Selection | null>(null);
	let camera = $state<CameraRequest | null>(null);
	let region = $state<Region['id']>('utah');
	let notice = $state<string | null>(null);
	let basemapKind = $state<BasemapKind | null>(null);
	let loadError = $state('');
	const basemapPref = getBasemapPref();

	let counts = $derived(listingCounts(listings));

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
		// CH-9: the "Plan notes" layer loads on its own, so a failure does not stop the other layers.
		api<FeatureCollection>(PLAN_NOTES_URL, { signal: ctrl.signal })
			.then((n) => {
				planNotes = n;
				if (focusNote !== null) selectNote(focusNote);
			})
			.catch((err) => {
				if (!ctrl.signal.aborted) loadError = errorText(err);
			});
		return () => ctrl.abort();
	});

	// A map link (section 7.5 form ?c=<lat>,<lon>,<zoom>&sel=note:<id>) sets the start view and opens a note.
	const focus = parseMapFocus(page.url);
	const focusNote = focus?.noteId ?? null;
	if (focus) {
		camera = { center: focus.center, zoom: focus.zoom, nonce: Date.now() };
		if (focusNote !== null) showPlanNotes();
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
		{planNotes}
		{visible}
		flavor={theme.effective}
		{basemapPref}
		{camera}
		onselect={(s) => (selection = s)}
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
			<button class="chip" class:on={visible.planNotes} aria-pressed={visible.planNotes} onclick={() => toggle('planNotes')} data-testid="chip-plan-notes">
				Plan notes ({planNotes.features.length})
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

	{#if selection}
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
