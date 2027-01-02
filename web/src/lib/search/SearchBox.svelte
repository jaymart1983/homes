<!--
	The master search of the map (owner, 2026-11-18). It searches the local index only: listing addresses, areas,
	places and File titles. No keystroke sends a request.
-->
<script lang="ts">
	import { dismiss } from '../components/dismiss';
	import { search, type SearchHit, type SearchIndex } from './search';

	interface Props {
		index: SearchIndex;
		onpick: (hit: SearchHit) => void;
	}
	let { index, onpick }: Props = $props();

	let query = $state('');
	let open = $state(false);
	let active = $state(0);
	let hits = $derived(search(index, query));
	const listId = 'map-search-results';

	function pick(hit: SearchHit) {
		onpick(hit);
		query = hit.label;
		open = false;
	}

	function onkeydown(e: KeyboardEvent) {
		if (e.key === 'ArrowDown') {
			e.preventDefault();
			open = true;
			active = Math.min(active + 1, hits.length - 1);
		} else if (e.key === 'ArrowUp') {
			e.preventDefault();
			active = Math.max(active - 1, 0);
		} else if (e.key === 'Enter') {
			if (open && hits[active]) {
				e.preventDefault();
				pick(hits[active]);
			}
		} else if (e.key === 'Escape') {
			open = false;
		}
	}
</script>

<div class="search" use:dismiss={{ onclose: () => (open = false), enabled: open }}>
	<input
		type="search"
		placeholder="Search addresses, places, Files"
		aria-label="Search the map and Files"
		role="combobox"
		aria-expanded={open && hits.length > 0}
		aria-controls={listId}
		aria-autocomplete="list"
		autocomplete="off"
		bind:value={query}
		oninput={() => ((open = true), (active = 0))}
		onfocus={() => (open = true)}
		onblur={() => setTimeout(() => (open = false), 150)}
		{onkeydown}
	/>
	{#if open && query.trim().length >= 2}
		<ul id={listId} role="listbox" class="results" data-testid="search-results">
			{#each hits as hit, i (hit.kind + hit.id)}
				<li role="option" aria-selected={i === active}>
					<button type="button" class:active={i === active} onmousedown={(e) => e.preventDefault()} onclick={() => pick(hit)}>
						<span class="label">{hit.label}</span>
						<span class="detail">{hit.kind === 'listing' ? `Listing · ${hit.detail}` : hit.detail}</span>
					</button>
				</li>
			{:else}
				<li class="none muted">No match</li>
			{/each}
		</ul>
	{/if}
</div>

<style>
	.search {
		position: relative;
		flex: 1 1 200px;
		min-width: 0;
		max-width: 420px;
	}
	input {
		box-shadow: var(--shadow);
	}
	.results {
		position: absolute;
		z-index: 30;
		top: calc(100% + 4px);
		left: 0;
		right: 0;
		margin: 0;
		padding: 4px;
		list-style: none;
		background: var(--surface-bg, var(--surface));
		border: var(--card-border, 1px solid var(--border-subtle));
		border-radius: var(--r-lg, var(--radius));
		box-shadow: var(--shadow-float, var(--shadow));
		backdrop-filter: blur(var(--surface-blur, 0px));
		-webkit-backdrop-filter: blur(var(--surface-blur, 0px));
		max-height: 60vh;
		overflow-y: auto;
	}
	.results button {
		display: flex;
		flex-direction: column;
		align-items: flex-start;
		width: 100%;
		border: none;
		background: none;
		padding: 6px 10px;
		text-align: left;
	}
	.results button.active,
	.results button:hover {
		background: var(--surface-2);
	}
	.label {
		font-weight: 600;
	}
	.detail {
		font-size: 0.85rem;
		color: var(--text-2);
	}
	.none {
		padding: 8px 10px;
	}
</style>
