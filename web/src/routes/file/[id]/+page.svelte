<!--
	One File in its own browser tab: /file/<id> (round 4, owner 2026-11-17). The app shell shows no page frame.
	- Left: the AiF thread, full height. Middle: the File text (folding sections, listing cards) and the Notes.
	- Right: a small map of the listings of the File (its height can change), then the File tiles.
	- A listing (a card, a link or a dot) opens the listing panel in this tab. The File does not move.
	- A click on a tile opens that File here and changes the address (no new tab).
	- The tab title is the File title. "Map" goes back to the map with the File open (?file=<id>).
	- Phone: the tabs AiF, File and Map (the map and the tiles).
-->
<script lang="ts">
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';
	import { onDestroy, onMount } from 'svelte';
	import { filesStore } from '../../../lib/files/files.svelte';
	import FileTiles from '../../../lib/files/FileTiles.svelte';
	import FileView from '../../../lib/files/FileView.svelte';
	import { parseId } from '../../../lib/links/deeplink';
	import { loadCards } from '../../../lib/listing/cards';
	import ListingPanel from '../../../lib/listing/ListingPanel.svelte';
	import MiniMap, { type MiniPoint } from '../../../lib/map/MiniMap.svelte';
	import { mapCommands } from '../../../lib/scope/scope.svelte';

	let id = $derived(parseId(page.params.id));
	let title = $state('File');
	let listingIds = $state<number[]>([]);
	let points = $state<MiniPoint[]>([]);
	let selected = $state<number | null>(null);

	function openHere(next: number): void {
		selected = null;
		void goto(resolve('/file/[id]', { id: String(next) }));
	}

	// Each File link in this tab (a tile, an AiF chip) opens the File here.
	filesStore.setOpener(openHere);
	onDestroy(() => filesStore.setOpener(null));

	// A listing link, a card or an AiF chip opens the listing panel in this tab.
	onMount(() =>
		mapCommands.on((cmd) => {
			if (cmd.kind === 'selectListing') selected = cmd.id;
		})
	);

	// The dots of the small map: the listings that the File names.
	$effect(() => {
		const ids = listingIds;
		let live = true;
		loadCards(ids)
			.then((cards) => {
				if (!live) return;
				points = cards
					.filter((c) => c.lat !== null && c.lon !== null)
					.map((c) => ({ id: c.id, lat: c.lat as number, lon: c.lon as number }));
			})
			.catch(() => {
				// The small map then shows no dot.
			});
		return () => {
			live = false;
		};
	});
</script>

<svelte:head><title>{title} · Files · Homes</title></svelte:head>

{#snippet side()}
	<div class="side">
		<div class="map-box" data-testid="file-page-map-box">
			<MiniMap {points} {selected} onpick={(lid) => (selected = lid)} />
		</div>
		<div class="tiles"><FileTiles activeId={id} onopen={openHere} /></div>
	</div>
{/snippet}

<main class="file-page" data-testid="file-page">
	<nav class="top">
		<!-- The path comes from resolve(). The query names the File to open. -->
		<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
		<a class="map" href={`${resolve('/')}?file=${id ?? ''}`} data-testid="file-page-map">‹ Map</a>
	</nav>
	<div class="body">
		{#if id}
			{#key id}
				<FileView
					{id}
					mode="page"
					tiles={side}
					tilesLabel="Map"
					ontitle={(t) => (title = t || 'File')}
					onlistings={(ids) => (listingIds = ids)}
				/>
			{/key}
		{:else}
			<p class="muted pad">This File does not exist.</p>
		{/if}
		{#if selected !== null}
			{#key selected}
				<ListingPanel listingId={selected} onclose={() => (selected = null)} />
			{/key}
		{/if}
	</div>
</main>

<style>
	.file-page {
		position: fixed;
		inset: 0;
		display: grid;
		grid-template-rows: auto minmax(0, 1fr);
		background: var(--surface);
	}
	.top {
		display: flex;
		align-items: center;
		padding: calc(4px + var(--safe-top)) 10px 4px;
		border-bottom: 1px solid var(--border);
		font-size: 0.9rem;
	}
	.map {
		color: var(--accent);
		font-weight: 600;
		text-decoration: none;
		padding: 4px 6px;
	}
	.body {
		position: relative;
		min-height: 0;
		display: grid;
	}
	.side {
		display: flex;
		flex-direction: column;
		min-height: 0;
		height: 100%;
	}
	/* The map box: drag its bottom edge to make it larger. */
	.map-box {
		height: 260px;
		min-height: 140px;
		max-height: 80%;
		resize: vertical;
		overflow: hidden;
		border-bottom: 1px solid var(--border);
		flex: none;
	}
	.tiles {
		flex: 1;
		min-height: 0;
		display: flex;
		flex-direction: column;
	}
	.pad {
		padding: 16px;
	}
	/* The listing panel opens over the right column, next to the small map. */
	.body :global([data-testid='listing-panel']) {
		top: 8px;
	}
</style>
