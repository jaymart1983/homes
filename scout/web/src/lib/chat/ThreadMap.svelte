<!--
	"Show on map" of a thread (subsystem-shared-chat.md 7.2): each chip of the thread as one map layer.
	The map uses the basemap choice of the main map. A tap on a point selects its chip.
	The list under the map shows each chip. A tap on a chip opens the record on the main map.
	The layer draws circles only. It loads no image and no URL from a message.
-->
<script lang="ts">
	import * as maplibregl from 'maplibre-gl';
	import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?url';
	import 'maplibre-gl/dist/maplibre-gl.css';
	import { onDestroy, onMount } from 'svelte';
	import { chooseBasemap } from '../map/basemap';
	import { REGIONS } from '../map/config';
	import { registerProtocols } from '../map/protocols';
	import { getBasemapPref } from '../prefs';
	import { theme } from '../theme.svelte';
	import RefChip from './RefChip.svelte';
	import type { Chip } from './types';

	let { chips }: { chips: Chip[] } = $props();

	const SOURCE = 'thread-chips';
	const LAYER = 'thread-chips-points';

	let container: HTMLDivElement;
	let map: maplibregl.Map | null = null;
	let destroyed = false;
	let selected = $state<string | null>(null);

	let withPoint = $derived(chips.filter((c) => c.point));

	maplibregl.setWorkerUrl(workerUrl);

	function key(c: Chip): string {
		return `${c.entity_type}:${c.entity_id}`;
	}

	function features() {
		return {
			type: 'FeatureCollection' as const,
			features: withPoint.map((c) => ({
				type: 'Feature' as const,
				geometry: { type: 'Point' as const, coordinates: [c.point!.lon, c.point!.lat] },
				properties: { key: key(c), entity_type: c.entity_type }
			}))
		};
	}

	function fit(m: maplibregl.Map) {
		if (!withPoint.length) return;
		const bounds = new maplibregl.LngLatBounds();
		for (const c of withPoint) bounds.extend([c.point!.lon, c.point!.lat]);
		m.fitBounds(bounds, { padding: 48, maxZoom: 14, duration: 0 });
	}

	function addLayer(m: maplibregl.Map) {
		const css = getComputedStyle(document.documentElement);
		const color = (name: string, fallback: string) => css.getPropertyValue(name).trim() || fallback;
		if (!m.getSource(SOURCE)) m.addSource(SOURCE, { type: 'geojson', data: features() });
		if (m.getLayer(LAYER)) return;
		m.addLayer({
			id: LAYER,
			type: 'circle',
			source: SOURCE,
			paint: {
				'circle-color': ['match', ['get', 'entity_type'], 'listing', color('--listing', '#c2410c'), 'area', color('--cluster', '#1f6f5c'), color('--plan-note', '#6d4bb8')],
				'circle-radius': 9,
				'circle-stroke-color': color('--surface', '#ffffff'),
				'circle-stroke-width': 3
			}
		});
	}

	onMount(() => {
		registerProtocols();
		(async () => {
			const basemap = await chooseBasemap(getBasemapPref(), location.origin, theme.effective);
			if (destroyed) return;
			const region = REGIONS[0];
			const m = new maplibregl.Map({
				container,
				style: basemap.style,
				center: region.center,
				zoom: region.zoom,
				attributionControl: { compact: true },
				dragRotate: false,
				pitchWithRotate: false
			});
			m.touchZoomRotate.disableRotation();
			m.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'top-right');
			m.on('style.load', () => {
				addLayer(m);
				fit(m);
			});
			m.on('click', (e) => {
				const r = 12;
				const hits = m.getLayer(LAYER)
					? m.queryRenderedFeatures(
							[
								[e.point.x - r, e.point.y - r],
								[e.point.x + r, e.point.y + r]
							],
							{ layers: [LAYER] }
						)
					: [];
				selected = hits.length ? String(hits[0].properties.key) : null;
			});
			map = m;
			// Read-only handle for the browser tests. It holds no secret.
			(window as unknown as { __scoutThreadMap?: unknown }).__scoutThreadMap = { map: m, layer: LAYER };
		})();
	});

	// New chips from the API.
	$effect(() => {
		const data = features();
		const source = map?.getSource(SOURCE) as maplibregl.GeoJSONSource | undefined;
		if (source && map) {
			source.setData(data);
			fit(map);
		}
	});

	onDestroy(() => {
		destroyed = true;
		map?.remove();
		map = null;
		delete (window as unknown as { __scoutThreadMap?: unknown }).__scoutThreadMap;
	});
</script>

<div class="map" bind:this={container} data-testid="thread-map"></div>
<ul class="list" data-testid="map-chips" aria-label="Records of the thread">
	{#each chips as c (key(c))}
		<li class:selected={selected === key(c)} data-on-map={c.point ? 'yes' : 'no'}>
			<RefChip type={c.entity_type} id={c.entity_id} name={c.name} slug={c.slug} />
			{#if !c.point}<span class="muted small">no point</span>{/if}
		</li>
	{/each}
</ul>

<style>
	.map {
		height: min(45vh, 360px);
		border: 1px solid var(--border);
		border-radius: var(--radius);
		overflow: hidden;
	}
	.list {
		list-style: none;
		display: flex;
		flex-wrap: wrap;
		gap: 6px;
		padding: 0;
		margin: 8px 0 0;
	}
	.list li {
		display: inline-flex;
		align-items: center;
		gap: 6px;
		max-width: 100%;
		min-width: 0;
		border-radius: 999px;
	}
	.list li.selected {
		box-shadow: 0 0 0 2px var(--accent);
	}
	.small {
		font-size: 0.8rem;
	}
</style>
