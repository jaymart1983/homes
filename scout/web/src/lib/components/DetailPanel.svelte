<!--
	Detail panel for a campground. Text only: no photo and no portal link.
	ListingPanel (lib/listing) shows a listing.
-->
<script lang="ts">
	import AddToFiles from '../files/AddToFiles.svelte';
	import { LEGACY_NOTE } from '../map/config';
	import type { Selection } from '../map/types';

	interface Props {
		selection: Extract<Selection, { kind: 'campground' }>;
		onclose: () => void;
	}
	let { selection, onclose }: Props = $props();

	function text(v: unknown): string {
		return v === null || v === undefined || v === '' ? '' : String(v);
	}
</script>

<aside class="panel" aria-label="Details" data-testid="detail-panel">
	<button class="close" onclick={onclose} aria-label="Close">×</button>
	{#if selection.kind === 'campground'}
		{@const p = selection.properties}
		<p class="kind">Campground</p>
		<h2>{text(p.name) || 'Campground'}</h2>
		{#if p.address_line || p.city}<p>{[text(p.address_line), text(p.city), text(p.state)].filter(Boolean).join(', ')}</p>{/if}
		{#if p.phone}<p>Phone: {text(p.phone)}</p>{/if}
		{#if p.website}<p class="mono small">Website: {text(p.website)}</p>{/if}
		{#if p.legacy}<p class="note">{LEGACY_NOTE}</p>{/if}
		{#if Number(p.id) > 0}<AddToFiles link={{ place_id: Number(p.id) }} title={text(p.name) || 'Campground'} kind="note" />{/if}
	{/if}
</aside>

<style>
	.panel {
		position: absolute;
		z-index: 15;
		background: var(--surface);
		box-shadow: var(--shadow);
		padding: 16px;
		overflow-y: auto;
		left: 8px;
		right: 8px;
		/* The map page sets --drive-h to the height of the Drive overlay. The panel stays above it. */
		bottom: calc(8px + var(--drive-h, 0px));
		max-height: 55%;
		border-radius: var(--radius);
	}
	@media (min-width: 800px) {
		.panel {
			left: auto;
			right: calc(8px + var(--files-w, 0px));
			top: 72px;
			bottom: calc(12px + var(--drive-h, 0px));
			width: 360px;
			max-height: none;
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
		text-transform: capitalize;
	}
	.small {
		font-size: 0.85rem;
	}
	h2 {
		padding-right: 40px;
	}
</style>
