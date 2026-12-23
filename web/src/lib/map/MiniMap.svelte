<!--
	A small map of a few listings (round 4): the File page shows the listings of its File.
	- The basemap rule of the main map: OpenFreeMap, then the local file (chooseBasemap).
	- Red dots for the listings. The selected listing is a large navy dot with a white edge.
	- A click on a dot calls onpick. The map fits the listings once, when they first arrive.
-->
<script lang="ts">
	import * as maplibregl from 'maplibre-gl';
	import type { GeoJSONSource, MapLayerMouseEvent } from 'maplibre-gl';
	import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?url';
	import 'maplibre-gl/dist/maplibre-gl.css';
	import { onDestroy, onMount } from 'svelte';
	import { getBasemapPref } from '../prefs';
	import { theme } from '../theme.svelte';
	import { chooseBasemap } from './basemap';
	import { MARKER } from './layers/listings';
	import { registerProtocols } from './protocols';

	export interface MiniPoint {
		id: number;
		lon: number;
		lat: number;
	}

	interface Props {
		points: MiniPoint[];
		selected: number | null;
		onpick: (id: number) => void;
	}
	let { points, selected, onpick }: Props = $props();

	const SRC = 'mini-listings';
	let box: HTMLDivElement;
	let map: maplibregl.Map | null = null;
	let ready = $state(false);
	let fitted = false;

	function data() {
		return {
			type: 'FeatureCollection' as const,
			features: points.map((p) => ({
				type: 'Feature' as const,
				id: p.id,
				geometry: { type: 'Point' as const, coordinates: [p.lon, p.lat] },
				properties: { id: p.id }
			}))
		};
	}

	onMount(() => {
		let live = true;
		maplibregl.setWorkerUrl(workerUrl);
		registerProtocols();
		void chooseBasemap(getBasemapPref(), location.origin, theme.effective).then((basemap) => {
			if (!live) return;
			const m = new maplibregl.Map({
				container: box,
				style: basemap.style,
				center: [-111.89, 40.62],
				zoom: 9,
				attributionControl: { compact: true },
				dragRotate: false,
				pitchWithRotate: false
			});
			m.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'top-right');
			m.on('load', () => {
				m.addSource(SRC, { type: 'geojson', data: data() });
				m.addLayer({
					id: 'mini-dots',
					type: 'circle',
					source: SRC,
					paint: { 'circle-color': MARKER.red, 'circle-radius': 6, 'circle-stroke-color': '#fff', 'circle-stroke-width': 1.5 }
				});
				m.addLayer({
					id: 'mini-selected',
					type: 'circle',
					source: SRC,
					filter: ['==', ['get', 'id'], -1],
					paint: { 'circle-color': MARKER.selected, 'circle-radius': 10, 'circle-stroke-color': '#fff', 'circle-stroke-width': 3 }
				});
				m.on('click', 'mini-dots', (e: MapLayerMouseEvent) => {
					const id = Number(e.features?.[0]?.properties?.id);
					if (Number.isInteger(id)) onpick(id);
				});
				m.on('mouseenter', 'mini-dots', () => (m.getCanvas().style.cursor = 'pointer'));
				m.on('mouseleave', 'mini-dots', () => (m.getCanvas().style.cursor = ''));
				ready = true;
			});
			map = m;
		});
		const ro = new ResizeObserver(() => map?.resize());
		ro.observe(box);
		return () => {
			live = false;
			ro.disconnect();
		};
	});

	onDestroy(() => {
		map?.remove();
		map = null;
	});

	// The listings: new data, and one fit when they first arrive.
	$effect(() => {
		const pts = points;
		if (!ready || !map) return;
		(map.getSource(SRC) as GeoJSONSource | undefined)?.setData(data());
		if (!fitted && pts.length) {
			fitted = true;
			const lons = pts.map((p) => p.lon);
			const lats = pts.map((p) => p.lat);
			map.fitBounds(
				[
					[Math.min(...lons), Math.min(...lats)],
					[Math.max(...lons), Math.max(...lats)]
				],
				{ padding: 36, maxZoom: 14, duration: 0 }
			);
		}
	});

	// The selected listing: on top, and in view.
	$effect(() => {
		const id = selected;
		if (!ready || !map) return;
		map.setFilter('mini-selected', ['==', ['get', 'id'], id ?? -1]);
		const p = points.find((x) => x.id === id);
		if (p && !map.getBounds().contains([p.lon, p.lat])) map.easeTo({ center: [p.lon, p.lat], duration: 400 });
	});
</script>

<div class="mini" bind:this={box} data-testid="mini-map" role="region" aria-label="Map of the File listings"></div>

<style>
	.mini {
		width: 100%;
		height: 100%;
		min-height: 120px;
	}
</style>
