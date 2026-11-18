<!--
	One File in its own browser tab: /file/<id> (round 4, owner 2026-11-17). The app shell shows no page frame.
	- Left: the AiF thread, full height. Middle: the File text (folding sections) and the Notes. Right: the tiles.
	- A click on a tile opens that File here and changes the address (no new tab).
	- The tab title is the File title. "Map" goes back to the map with the File open (?file=<id>).
	- The same live updates as on the map: the research status in AiF and the File text while AiR writes it.
-->
<script lang="ts">
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';
	import { onDestroy } from 'svelte';
	import { filesStore } from '../../../lib/files/files.svelte';
	import FileTiles from '../../../lib/files/FileTiles.svelte';
	import FileView from '../../../lib/files/FileView.svelte';
	import { parseId } from '../../../lib/links/deeplink';

	let id = $derived(parseId(page.params.id));
	let title = $state('File');

	function openHere(next: number): void {
		void goto(resolve('/file/[id]', { id: String(next) }));
	}

	// Each File link in this tab (a tile, an AiF chip) opens the File here.
	filesStore.setOpener(openHere);
	onDestroy(() => filesStore.setOpener(null));
</script>

<svelte:head><title>{title} · Scout Files</title></svelte:head>

{#snippet tiles()}
	<FileTiles activeId={id} onopen={openHere} />
{/snippet}

<main class="file-page" data-testid="file-page">
	<nav class="top">
		<!-- The path comes from resolve(). The query names the File to open. -->
		<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
		<a class="map" href={`${resolve('/')}?file=${id ?? ''}`} data-testid="file-page-map">‹ Map</a>
	</nav>
	{#if id}
		{#key id}
			<FileView {id} mode="page" {tiles} ontitle={(t) => (title = t || 'File')} />
		{/key}
	{:else}
		<p class="muted pad">This File does not exist.</p>
	{/if}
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
	.pad {
		padding: 16px;
	}
</style>
