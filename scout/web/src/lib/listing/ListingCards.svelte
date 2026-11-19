<!--
	A row of listing cards (round 4): a list of 3 or more listings in a File or an AiF reply.
	Each card has the cover photo (lazy, from the photo proxy only), the price, the facts and the address.
	A rated listing shows the rating badge (./RatingBadge.svelte) on its photo.
	A click calls onpick. The text with the links stays as it is.
-->
<script lang="ts">
	import { price as formatPrice } from '../format';
	import { factsText, loadCards, type ListingCard } from './cards';
	import RatingBadge from './RatingBadge.svelte';

	interface Props {
		ids: number[];
		onpick: (id: number) => void;
	}
	let { ids, onpick }: Props = $props();

	let cards = $state<ListingCard[]>([]);
	let key = $derived(ids.join(','));

	$effect(() => {
		const want = key ? key.split(',').map(Number) : [];
		let live = true;
		loadCards(want)
			.then((c) => {
				if (live) cards = c;
			})
			.catch(() => {
				// The text still has the listing links.
			});
		return () => {
			live = false;
		};
	});
</script>

{#if cards.length}
	<div class="cards" data-testid="listing-cards">
		{#each cards as c (c.id)}
			<button type="button" class="card" data-testid="listing-card" data-listing={c.id} onclick={() => onpick(c.id)}>
				<RatingBadge listingId={c.id} />
				{#if c.thumb}
					<img src={c.thumb} alt="" loading="lazy" referrerpolicy="no-referrer" />
				{:else}
					<span class="noimg" aria-hidden="true">⌂</span>
				{/if}
				<span class="price">{formatPrice(c.price)}</span>
				<span class="facts">{factsText(c)}</span>
				<span class="addr">{[c.address, c.city].filter(Boolean).join(', ')}</span>
			</button>
		{/each}
	</div>
{/if}

<style>
	.cards {
		display: grid;
		grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
		gap: 8px;
		margin: 6px 0;
	}
	.card {
		/* The rating badge sits in the upper left corner of the photo. */
		position: relative;
		display: flex;
		flex-direction: column;
		align-items: stretch;
		text-align: left;
		padding: 0 0 6px;
		height: auto;
		min-height: 0;
		overflow: hidden;
		border-radius: 10px;
		gap: 2px;
	}
	.card:hover {
		border-color: var(--accent);
	}
	img,
	.noimg {
		width: 100%;
		aspect-ratio: 4 / 3;
		object-fit: cover;
		background: var(--surface-2);
		display: grid;
		place-items: center;
		color: var(--text-2);
		font-size: 1.6rem;
	}
	.price {
		font-weight: 700;
		padding: 2px 8px 0;
	}
	.facts,
	.addr {
		font-size: 0.78rem;
		color: var(--text-2);
		padding: 0 8px;
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}
</style>
