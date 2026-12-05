<!--
	The listing data column of the photo overlay (./PhotoOverlay.svelte, owner 2026-11-18). It uses the same parts as
	the listing panel: the head with the round buttons and the mortgage lines (./ListingHead.svelte), the research
	status, the tabs Details and Research (./ListingTabBar.svelte), the Mortgage section and the facts
	(./ListingFacts.svelte). The round Research button shows the Research tab of this column.
-->
<script lang="ts">
	import { tick } from 'svelte';
	import ResearchStatus from '../candidates/ResearchStatus.svelte';
	import MortgageSection from '../mortgage/MortgageSection.svelte';
	import ListingFacts from './ListingFacts.svelte';
	import ListingHead from './ListingHead.svelte';
	import ListingTabBar from './ListingTabBar.svelte';
	import ResearchTab from './ResearchTab.svelte';
	import type { Listing } from './types';

	interface Props {
		listing: Listing;
		/** The area report shows in the listing panel: the overlay closes first. */
		onreport: () => void;
		/** A research ref opens its panel in the listing panel: the overlay closes first. */
		onref: (panel: string) => void;
		/** An action that opens another panel or window: close the overlay first, then run it. */
		leave: (action: () => void) => void;
	}
	let { listing, onreport, onref, leave }: Props = $props();

	let tab = $state<'details' | 'research'>('details');
	let tabBar = $state<{ reveal: () => void } | null>(null);

	async function showResearch(): Promise<void> {
		tab = 'research';
		await tick();
		tabBar?.reveal();
	}
</script>

<div class="summary" data-testid="listing-summary">
	<ListingHead {listing} {onreport} onresearch={showResearch} {leave} />
	<ResearchStatus listingId={listing.id} onopen={showResearch} />
	<ListingTabBar bind:tab bind:this={tabBar} />
	{#if tab === 'research'}
		<ResearchTab listingId={listing.id} {onref} />
	{:else}
		<MortgageSection listingId={listing.id} />
		<ListingFacts {listing} />
	{/if}
</div>
