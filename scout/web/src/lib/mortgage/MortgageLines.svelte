<!--
	The two mortgage lines under the sale price of the listing pane (owner, 2026-11-18). Always visible, one line each.
	- "Mortgage $X/mo": PITI at our market estimate with no incentive.
	- "With incentive $Y/mo": only with an incentive. The detected incentive of the listing first, else our best
	  lender offer. A temporary buydown shows the year 1 payment with the temp marker, then "→ $Z from yr 3".
	Each line has a small tooltip (data-tip, lib/components/tooltip.ts) with the rate and its source.
-->
<script lang="ts">
	import TempRate from '../components/TempRate.svelte';
	import { dollars } from './calc';
	import { getEstimate } from './estimates';
	import type { ListingEstimate } from './types';

	let { listingId }: { listingId: number } = $props();

	let est = $state<ListingEstimate | null>(null);

	$effect(() => {
		const id = listingId;
		est = null;
		getEstimate(id)
			.then((r) => {
				if (id === listingId) est = r;
			})
			.catch(() => {
				// No line. The Mortgage section below shows the error.
			});
	});

	const conv = $derived(est?.conventional ?? null);
	const inc = $derived(est?.incentive ?? null);
</script>

{#if conv}
	<div class="mlines" data-testid="mortgage-lines">
		<button type="button" class="tip line" data-tip={`PITI at ${conv.rate_note}. Estimate.`} data-testid="mortgage-line">
			Mortgage <b>{dollars(conv.monthly.total)}/mo</b>
		</button>
		{#if inc}
			<span class="line" data-testid="incentive-line">
				<button type="button" class="tip" data-tip={`${inc.label}. Source: ${inc.source}.`}>With incentive</button>
				{#if inc.temporary && inc.explain}
					<TempRate text={`${dollars(inc.monthly.total)}/mo${inc.kind === 'relative_buydown' ? ' yr 1' : ''}`} tip={inc.explain} tag={inc.kind === 'advertised_rate' ? 'teaser' : 'temp'} />
					<span class="after">→ {dollars(inc.long_monthly.total)}{inc.long_from ? ` from yr ${inc.long_from}` : ' at market'}</span>
				{:else}
					<b>{dollars(inc.monthly.total)}/mo</b>
				{/if}
			</span>
		{/if}
	</div>
{/if}

<style>
	.mlines {
		display: flex;
		flex-direction: column;
		gap: 1px;
		margin: -2px 0 6px;
		font-size: 0.9rem;
	}
	.line {
		width: fit-content;
		max-width: 100%;
	}
	.tip {
		display: inline;
		min-height: 0;
		padding: 0;
		border: 0;
		border-radius: 0;
		background: none;
		font: inherit;
		color: inherit;
		text-align: left;
		cursor: help;
	}
	.line b {
		font-variant-numeric: tabular-nums;
	}
	.after {
		color: var(--text-2);
		font-variant-numeric: tabular-nums;
	}
</style>
