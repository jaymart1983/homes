<!-- A small card for an area that the search picked (a neighborhood, a city or a ZIP). It has "Add to Files". -->
<script lang="ts">
	import AddToFiles from '../files/AddToFiles.svelte';

	interface Props {
		areaId: number;
		name: string;
		detail: string;
		onclose: () => void;
	}
	let { areaId, name, detail, onclose }: Props = $props();
</script>

<aside class="panel" aria-label="Area" data-testid="area-card">
	<button class="close" onclick={onclose} aria-label="Close">×</button>
	<p class="kind">{detail}</p>
	<h2>{name}</h2>
	<AddToFiles link={{ area_id: areaId }} title={name} kind="neighborhood" />
</aside>

<style>
	.panel {
		position: absolute;
		z-index: 15;
		background: var(--surface);
		box-shadow: var(--shadow);
		padding: 14px 16px 16px;
		left: 8px;
		right: 8px;
		bottom: 8px;
		border-radius: var(--radius);
	}
	@media (min-width: 800px) {
		.panel {
			left: auto;
			right: calc(8px + var(--files-w, 0px));
			top: 72px;
			bottom: auto;
			width: 300px;
		}
	}
	.close {
		position: absolute;
		top: 4px;
		right: 4px;
		width: var(--touch);
		padding: 0;
		border: none;
		background: none;
		font-size: 1.6rem;
	}
	.kind {
		color: var(--text-2);
		font-size: 0.85rem;
		margin: 0 0 4px;
	}
	h2 {
		padding-right: 40px;
		margin: 0 0 10px;
		font-size: 1.2rem;
	}
</style>
