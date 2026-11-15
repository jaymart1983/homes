<!-- Map (start view): region switch, layer chips, map, detail panel (PLAN.md section 9.2). -->
<script lang="ts">
	import { onMount } from 'svelte';
	import { api, errorText } from '../lib/api';
	import DetailPanel from '../lib/components/DetailPanel.svelte';
	import type { BasemapKind } from '../lib/map/basemap';
	import { LEGACY_NOTE, REGIONS, type Region } from '../lib/map/config';
	import { EMPTY, listingCounts, type FeatureCollection } from '../lib/map/layers';
	import MapView from '../lib/map/MapView.svelte';
	import HeatLegendView from '../lib/map/HeatLegend.svelte';
	import { HEAT_OFF, loadHeatConfig, type HeatConfig, type HeatLegend, type HeatMeasure } from '../lib/map/heat';
	import type { CameraRequest, Selection } from '../lib/map/types';
	import { getBasemapPref, getLayerPrefs, setLayerPrefs } from '../lib/prefs';
	import { theme } from '../lib/theme.svelte';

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

	// OPT-HEAT: optional price heat layer. The chip shows only when the server switch is on.
	let heatConfig = $state<HeatConfig>(HEAT_OFF);
	let heatOn = $state(saved.heat === true);
	let heatKind = $state<HeatMeasure>('price');
	let heatLegend = $state<HeatLegend | null>(null);
	let heatError = $state('');
	let heatMeasure = $derived<HeatMeasure | null>(heatConfig.enabled && heatOn ? heatKind : null);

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
		loadHeatConfig(ctrl.signal).then((c) => (heatConfig = c));
		return () => ctrl.abort();
	});

	function toggle(key: 'listings' | 'campgrounds') {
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
</script>

<svelte:head><title>Map · Scout Guide</title></svelte:head>

<div class="wrap" data-basemap={basemapKind ?? ''}>
	<MapView
		{listings}
		{campgrounds}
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
			{#if heatConfig.enabled}
				<button class="chip" class:on={heatOn} aria-pressed={heatOn} onclick={toggleHeat} data-testid="heat-chip">
					Price heat
				</button>
			{/if}
		</div>
	</div>

	<div class="notes">
		{#if counts.legacy > 0 && visible.listings}
			<p class="note" data-testid="legacy-banner">Listings: {LEGACY_NOTE}</p>
		{/if}
		{#if notice}<p class="note" data-testid="basemap-notice">{notice}</p>{/if}
		{#if loadError}<p class="note error" role="alert">{loadError}</p>{/if}
		{#if heatMeasure}
			<HeatLegendView legend={heatLegend} measure={heatKind} onmeasure={(m) => (heatKind = m)} />
		{/if}
		{#if heatMeasure && heatError}<p class="note error" role="alert">{heatError}</p>{/if}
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
