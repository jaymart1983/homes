<!--
	Status line under the Favorite button (subsystem-ai-agents.md section 8.3, work package AG-9):
	"Research queued", "Research running", "Research ready", "Research waits for the weekly limit" or
	"Research failed". The line loads again when the favorite marks of the listing change.
	A load error shows nothing, because the line is not necessary for the panel.
-->
<script lang="ts">
	import { listingMarks } from '../listing/marks.svelte';
	import { loadResearch, type ResearchStatus } from './candidates';

	interface Props {
		listingId: number;
		onopen?: () => void;
	}
	let { listingId, onopen }: Props = $props();

	let status = $state<ResearchStatus | null>(null);
	let favoriteCount = $derived(listingMarks.of(listingId).filter((m) => m.is_favorite).length);

	$effect(() => {
		const id = listingId;
		void favoriteCount;
		const ctrl = new AbortController();
		loadResearch(id, null, ctrl.signal)
			.then((r) => (status = r.status))
			.catch(() => {
				if (!ctrl.signal.aborted) status = null;
			});
		return () => ctrl.abort();
	});
</script>

{#if status}
	<p class="status" role="status" data-testid="research-status">
		{status.text}
		{#if status.report_ready && onopen}<button class="link" onclick={onopen}>Open the report</button>{/if}
	</p>
{/if}

<style>
	.status {
		margin: 0 0 8px;
		font-size: 0.9rem;
		color: var(--accent);
	}
	.link {
		border: none;
		background: none;
		padding: 0 4px;
		min-height: 0;
		color: var(--accent);
		text-decoration: underline;
		font-size: 0.9rem;
	}
</style>
