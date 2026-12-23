<!--
	The Files part of the one Filter panel of the map (owner, 2026-11-18): show the Files by visit, and the order
	of the tiles. The tile stack applies the choice (files.svelte.ts shownTiles).
-->
<script lang="ts">
	import { filesStore, type FilesShow, type FilesSort } from './files.svelte';

	const SHOW: [FilesShow, string][] = [
		['all', 'All'],
		['visited', 'Visited'],
		['todo', 'Not visited']
	];
	const SORT: [FilesSort, string][] = [
		['recent', 'Recent change'],
		['todo', 'Not visited first'],
		['visited', 'Visited first']
	];
</script>

<div class="files-filter" data-testid="files-filter">
	<span class="label" id="files-show">Show</span>
	<div class="seg" role="radiogroup" aria-labelledby="files-show">
		{#each SHOW as [k, label] (k)}
			<button type="button" role="radio" aria-checked={filesStore.visitShow === k} class:on={filesStore.visitShow === k} onclick={() => (filesStore.visitShow = k)}>{label}</button>
		{/each}
	</div>
	<label class="label" for="files-sort">Sort</label>
	<select id="files-sort" data-testid="files-sort" value={filesStore.visitSort} onchange={(e) => (filesStore.visitSort = e.currentTarget.value as FilesSort)}>
		{#each SORT as [k, label] (k)}<option value={k}>{label}</option>{/each}
	</select>
</div>

<style>
	.files-filter {
		display: grid;
		grid-template-columns: auto 1fr;
		align-items: center;
		gap: 8px 12px;
	}
	.label {
		font-size: 0.9rem;
		margin: 0;
	}
	.seg {
		display: inline-flex;
		background: var(--surface-2);
		border-radius: var(--radius);
		padding: 2px;
		justify-self: start;
	}
	.seg button {
		border: none;
		background: none;
		padding: 0 12px;
		min-height: 36px;
		font-size: 0.88rem;
	}
	.seg button.on {
		background: var(--accent);
		color: var(--accent-text);
		font-weight: 600;
	}
</style>
