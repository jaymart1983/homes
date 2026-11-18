<!--
	Result list of a stack: the listings that share one map point (a condo building or one shared legacy point).
	A tap on a row opens the listing panel.
-->
<script lang="ts">
	import { count, price } from '../format';
	import type { FeatureCollection } from '../map/layers/listings';

	interface Props {
		ids: number[];
		listings: FeatureCollection;
		onpick: (id: number) => void;
		onclose: () => void;
	}
	let { ids, listings, onpick, onclose }: Props = $props();

	let rows = $derived.by(() => {
		const want = new Set(ids);
		return listings.features
			.filter((f) => want.has(Number(f.id ?? f.properties?.id)))
			.map((f) => ({ id: Number(f.id ?? f.properties?.id), p: f.properties ?? {} }))
			.sort((a, b) => Number(a.p.list_price ?? 0) - Number(b.p.list_price ?? 0));
	});

	function line(p: Record<string, unknown>): string {
		return [count(p.beds, 'bd'), count(p.baths, 'ba'), count(p.sqft, 'sq ft')].filter(Boolean).join(' · ');
	}
</script>

<aside class="panel" aria-label="Listings at this point" data-testid="stack-list">
	<button class="close" onclick={onclose} aria-label="Close">×</button>
	<h2>{rows.length} listings at this point</h2>
	<ul>
		{#each rows as r (r.id)}
			<li>
				<button onclick={() => onpick(r.id)}>
					<span class="price">{price(r.p.list_price)}</span>
					<span>{[r.p.address_line, r.p.unit ? `Unit ${r.p.unit}` : ''].filter(Boolean).join(' ')}</span>
					<span class="muted small">{line(r.p)}</span>
				</button>
			</li>
		{/each}
	</ul>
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
			width: 380px;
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
	h2 {
		font-size: 1.1rem;
		padding-right: 40px;
	}
	ul {
		list-style: none;
		margin: 0;
		padding: 0;
	}
	li button {
		display: flex;
		flex-direction: column;
		align-items: flex-start;
		width: 100%;
		text-align: left;
		padding: 8px 12px;
		margin-bottom: 6px;
	}
	.price {
		font-weight: 600;
	}
	.small {
		font-size: 0.85rem;
	}
</style>
