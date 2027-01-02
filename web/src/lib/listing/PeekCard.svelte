<!--
	A small listing preview card next to the pointer (owner, 2026-11-18): the photo, a bold first line and short lines.
	The File tile addresses (../files/FileStack.svelte) and the map listing pins (../map/MapView.svelte) use it.
	- The card has a fixed position in the window (./peek.ts). It takes no pointer events.
	- The photo comes from the signed proxy host only. The caller passes a URL from proxyImage() or null.
-->
<script lang="ts">
	import { peekPosition, PEEK_W } from './peek';
	import RatingBadge from './RatingBadge.svelte';

	interface Props {
		/** The pointer x and the vertical middle of the target, in window px. */
		x: number;
		mid: number;
		photo: string | null;
		/** The mark when no photo shows. Null: no photo space. */
		icon?: string | null;
		/** The kind of the map feature (./../map/peeks.ts), for the tests. */
		kind?: string;
		title: string;
		lines?: string[];
		testid?: string;
		/** A listing card: the rating badge of the listing shows on the photo (./RatingBadge.svelte). */
		listingId?: number | null;
	}
	let { x, mid, photo, icon = '⌂', kind, title, lines = [], testid = 'peek-card', listingId = null }: Props = $props();

	let cardH = $state(170);
	let winW = $state(1280);
	let winH = $state(800);
	let pos = $derived(peekPosition(x, mid, cardH, winW, winH));
</script>

<svelte:window bind:innerWidth={winW} bind:innerHeight={winH} />

<div class="card" data-testid={testid} style:left={`${pos.left}px`} style:top={`${pos.top}px`} style:width={`${PEEK_W}px`} bind:offsetHeight={cardH} role="tooltip" data-kind={kind}>
	{#if photo || icon !== null}
		<span class="ph">
			{#if photo}
				<img src={photo} alt="" referrerpolicy="no-referrer" />
			{:else}
				<span class="noimg" aria-hidden="true">{icon}</span>
			{/if}
			{#if listingId !== null}<RatingBadge {listingId} />{/if}
		</span>
	{/if}
	<span class="c-title">{title}</span>
	{#each lines.filter(Boolean) as line, i (i)}
		<span class="c-sub">{line}</span>
	{/each}
</div>

<style>
	.card {
		position: fixed;
		z-index: 700;
		background: var(--surface-bg, var(--surface));
		border: var(--card-border, 1px solid var(--border-subtle));
		border-radius: var(--r-lg, var(--radius));
		box-shadow: var(--shadow-float, var(--shadow));
		backdrop-filter: blur(var(--surface-blur, 0px));
		-webkit-backdrop-filter: blur(var(--surface-blur, 0px));
		padding: 6px;
		display: flex;
		flex-direction: column;
		gap: 2px;
		/* A parent can set pointer-events on its children. The card never takes the pointer. */
		pointer-events: none !important;
		animation: card-in 0.18s ease-out;
	}
	.ph {
		position: relative;
		display: block;
	}
	img,
	.noimg {
		display: block;
		width: 100%;
		height: 118px;
		object-fit: cover;
		border-radius: 6px;
		background: var(--surface-2);
	}
	.noimg {
		display: grid;
		place-items: center;
		font-size: 2rem;
		color: var(--text-2);
	}
	.c-title {
		font-weight: 650;
		font-size: 0.85rem;
	}
	.c-sub {
		font-size: 0.78rem;
		color: var(--text-2);
	}
	@keyframes card-in {
		from {
			opacity: 0;
			transform: translateX(6px);
		}
	}
	@media (prefers-reduced-motion: reduce) {
		.card {
			animation: none;
		}
	}
</style>
