<!--
	Legend of the price heat layer (work package OPT-HEAT). Plain text only.
	The low and high values are the 5th and 95th percentiles of the cell medians in the view.
-->
<script lang="ts">
	import type { HeatLegend, HeatMeasure } from './heat';

	interface Props {
		legend: HeatLegend | null;
		measure: HeatMeasure;
		onmeasure: (m: HeatMeasure) => void;
	}

	let { legend, measure, onmeasure }: Props = $props();

	const usd0 = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 });

	function short(v: number, m: HeatMeasure): string {
		if (m === 'ppsf') return `${usd0.format(v)}/sq ft`;
		if (v >= 1_000_000) return `$${(v / 1_000_000).toFixed(2)}M`;
		return `$${Math.round(v / 1000)}k`;
	}
</script>

<div class="legend" data-testid="heat-legend">
	<div class="seg" role="group" aria-label="Heat measure">
		<button class:on={measure === 'price'} aria-pressed={measure === 'price'} onclick={() => onmeasure('price')}>Price</button>
		<button class:on={measure === 'ppsf'} aria-pressed={measure === 'ppsf'} onclick={() => onmeasure('ppsf')}>$/sq ft</button>
	</div>
	{#if legend}
		<div class="scale">
			<span>{short(legend.low, legend.measure)}</span>
			<i class="bar" aria-hidden="true"></i>
			<span>{short(legend.high, legend.measure)}</span>
		</div>
		<p class="hint">Median of each cell. Cells with {legend.min_count} or more homes.</p>
	{:else}
		<p class="hint">No cell in this view.</p>
	{/if}
</div>

<style>
	.legend {
		background: var(--surface);
		color: var(--text);
		border-radius: var(--radius);
		box-shadow: var(--shadow);
		padding: 8px 10px;
		display: flex;
		flex-direction: column;
		gap: 6px;
		max-width: 260px;
		pointer-events: auto;
	}
	.seg {
		display: flex;
		gap: 4px;
	}
	.seg button {
		min-height: 44px;
		padding: 0 12px;
		border-radius: var(--radius);
	}
	.seg button.on {
		background: var(--accent);
		color: var(--accent-text);
	}
	.scale {
		display: flex;
		align-items: center;
		gap: 8px;
		font-size: 0.85rem;
	}
	.bar {
		flex: 1;
		height: 10px;
		min-width: 80px;
		border-radius: 5px;
		background: linear-gradient(
			90deg,
			var(--heat-low, #2c7bb6),
			var(--heat-mid, #ffd166),
			var(--heat-high, #d7191c)
		);
	}
	.hint {
		margin: 0;
		font-size: 0.8rem;
		color: var(--text-2);
	}
</style>
