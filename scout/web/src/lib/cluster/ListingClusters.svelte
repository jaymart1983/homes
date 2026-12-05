<!--
	Cluster lines of the listing panel (work package AI-11b, subsystem-area-intel.md section 7.6).
	One line for each saved rule with a stored cluster within 800 m: "Inside cluster X" or "320 m from cluster X".
	The part shows nothing when no rule has a cluster near the listing, or when the request fails.
-->
<script lang="ts">
	import { loadListingLines } from './api';
	import { INTENT_LABEL, lineText, type ListingLine } from './rules';

	let { listingId }: { listingId: number } = $props();
	let lines = $state<ListingLine[]>([]);

	$effect(() => {
		const id = listingId;
		lines = [];
		const ctrl = new AbortController();
		loadListingLines(id, ctrl.signal)
			.then((r) => (lines = r))
			.catch(() => {
				// The listing panel then shows no cluster line.
			});
		return () => ctrl.abort();
	});
</script>

{#if lines.length}
	<ul class="lines" data-testid="listing-clusters">
		{#each lines as l (l.rule_id)}
			<li title={`${INTENT_LABEL[l.intent]} rule. ${l.n_places} places. Straight-line distance.`}>
				<span class="dot" style:background={l.color}></span>{lineText(l)}
			</li>
		{/each}
	</ul>
{/if}

<style>
	.lines {
		list-style: none;
		padding: 0;
		margin: 8px 0;
		font-size: 0.9rem;
	}
	.lines li {
		display: flex;
		align-items: center;
		gap: 6px;
		padding: 2px 0;
	}
	.dot {
		width: 10px;
		height: 10px;
		border-radius: 50%;
		flex: none;
	}
</style>
