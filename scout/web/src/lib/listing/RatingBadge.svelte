<!--
	The rating badge of a listing thumbnail (owner, 2026-11-18): a small chip in the upper left corner.
	- The emojis follow the rule of the map pills (./ratings.ts): the persons first, at most 2. A rating of
	  AiR or AiF only gets a small sparkle. The tooltip names each rater and the level.
	- The data comes from the marks that the map page loads (./marks.svelte.ts). The badge sends no request.
	- The parent must have position: relative. A listing with no rating shows no badge.
-->
<script lang="ts">
	import { session } from '../session.svelte';
	import { listingMarks } from './marks.svelte';
	import { ratingBadge } from './ratings';

	let { listingId }: { listingId: number } = $props();

	let badge = $derived(ratingBadge(listingMarks.rows, listingId, session.user?.id ?? null));
</script>

{#if badge}
	<span class="rbadge" data-testid="rating-badge" title={badge.title} aria-label={badge.title}
		>{badge.emojis.join('')}{#if badge.ai}<span class="spark" aria-hidden="true">✦</span>{/if}</span
	>
{/if}

<style>
	.rbadge {
		position: absolute;
		z-index: 1;
		top: 4px;
		left: 4px;
		display: inline-flex;
		align-items: center;
		gap: 1px;
		padding: 1px 6px;
		border-radius: 999px;
		background: rgb(255 255 255 / 0.82);
		backdrop-filter: blur(3px);
		box-shadow: 0 1px 3px rgb(0 0 0 / 0.25);
		font-size: 0.85rem;
		line-height: 1.35;
		pointer-events: auto;
	}
	.spark {
		color: #e0a800;
		font-size: 0.65rem;
		align-self: flex-start;
	}
</style>
