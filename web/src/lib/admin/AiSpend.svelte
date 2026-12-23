<!-- Admin > Settings > AI cost: the AiR spend of this month against the hard cap (GET /api/air/spend, AIR-PLAN 3.5). -->
<script lang="ts">
	import { onMount } from 'svelte';
	import { api } from '../api';
	import InfoTip from './InfoTip.svelte';

	interface Spend {
		cap_usd: number;
		spent_usd: number;
		reserved_usd: number;
		period_start: string;
		resets_on: string;
		paused: boolean;
	}

	let spend = $state<Spend | null>(null);
	let failed = $state(false);

	const usd = (v: number) => `$${v.toFixed(2)}`;

	/** A date with no time (YYYY-MM-DD). The text shows the same day in each time zone. */
	function day(v: string): string {
		const d = new Date(/^\d{4}-\d{2}-\d{2}$/.test(v) ? v + 'T00:00:00Z' : v);
		if (Number.isNaN(d.getTime())) return v;
		return d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric', timeZone: 'UTC' });
	}

	onMount(() => {
		api<Spend>('/api/air/spend')
			.then((s) => (spend = s))
			.catch(() => (failed = true));
	});
</script>

<section class="card" aria-labelledby="ai-cost-h" data-testid="ai-cost">
	<h2 id="ai-cost-h">AI cost <InfoTip text="AiR stops at the monthly cap. The cap resets on the first day of the month." /></h2>
	{#if spend}
		<p data-testid="ai-cost-spent"><strong>{usd(spend.spent_usd)}</strong> of {usd(spend.cap_usd)}</p>
		{#if spend.reserved_usd > 0}<p class="muted small">Reserved {usd(spend.reserved_usd)}</p>{/if}
		<p class="muted small">Resets {day(spend.resets_on)}</p>
		{#if spend.paused}<p class="note" data-testid="ai-cost-paused">Paused at the cap</p>{/if}
	{:else if failed}
		<p class="muted">Not available</p>
	{:else}
		<p class="muted">Loading…</p>
	{/if}
</section>

<style>
	p {
		margin: 4px 0;
	}
	.small {
		font-size: 0.85rem;
	}
</style>
