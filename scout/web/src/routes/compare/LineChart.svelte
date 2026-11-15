<!--
	Line chart for the compare view (work package CMP-01). One line for each area. One source for each chart.
	The chart is SVG made by Svelte. It uses no HTML string and no chart library.
-->
<script lang="ts">
	import { axisText, valueText } from './compare';

	interface Point {
		x: string;
		y: number | null;
	}
	interface Series {
		name: string;
		points: Point[];
	}

	let { title, unit, series }: { title: string; unit: string; series: Series[] } = $props();

	const W = 640;
	const H = 240;
	const PAD = { left: 56, right: 12, top: 12, bottom: 28 };
	const COLORS = ['var(--chart-1)', 'var(--chart-2)', 'var(--chart-3)', 'var(--chart-4)'];

	const xs = $derived([...new Set(series.flatMap((s) => s.points.map((p) => p.x)))].sort());
	const values = $derived(
		series.flatMap((s) => s.points.map((p) => p.y)).filter((v): v is number => v !== null && Number.isFinite(v))
	);
	const yMin = $derived(values.length ? Math.min(0, ...values) : 0);
	const yMax = $derived(values.length ? Math.max(...values) : 1);
	const span = $derived(yMax - yMin || 1);

	function px(x: string): number {
		const i = xs.indexOf(x);
		const n = Math.max(xs.length - 1, 1);
		return PAD.left + (i / n) * (W - PAD.left - PAD.right);
	}
	function py(y: number): number {
		return PAD.top + (1 - (y - yMin) / span) * (H - PAD.top - PAD.bottom);
	}
	function path(points: Point[]): string {
		let d = '';
		let pen = false;
		for (const p of points) {
			if (p.y === null || !Number.isFinite(p.y)) {
				pen = false;
				continue;
			}
			d += `${pen ? 'L' : 'M'}${px(p.x).toFixed(1)},${py(p.y).toFixed(1)} `;
			pen = true;
		}
		return d.trim();
	}
	const ticks = $derived([yMin, yMin + span / 2, yMax]);
	const last = $derived(
		series.map((s) => {
			const p = [...s.points].reverse().find((q) => q.y !== null);
			return p ? valueText(p.y, unit) : 'No data';
		})
	);
</script>

<figure class="chart">
	<figcaption>{title}</figcaption>
	{#if values.length === 0}
		<p class="muted">No data for this chart yet.</p>
	{:else}
		<svg viewBox="0 0 {W} {H}" role="img" aria-label={title}>
			{#each ticks as t (t)}
				<line class="grid" x1={PAD.left} x2={W - PAD.right} y1={py(t)} y2={py(t)} />
				<text class="axis" x={PAD.left - 6} y={py(t) + 4} text-anchor="end">{axisText(t, unit)}</text>
			{/each}
			{#if xs.length}
				<text class="axis" x={PAD.left} y={H - 8}>{xs[0]}</text>
				<text class="axis" x={W - PAD.right} y={H - 8} text-anchor="end">{xs[xs.length - 1]}</text>
			{/if}
			{#each series as s, i (s.name)}
				<path d={path(s.points)} fill="none" stroke={COLORS[i % COLORS.length]} stroke-width="2" />
				{#if s.points.filter((p) => p.y !== null).length === 1}
					{#each s.points.filter((p) => p.y !== null) as p (p.x)}
						<circle cx={px(p.x)} cy={py(p.y ?? 0)} r="3" fill={COLORS[i % COLORS.length]} />
					{/each}
				{/if}
			{/each}
		</svg>
	{/if}
	<ul class="legend">
		{#each series as s, i (s.name)}
			<li><span class="swatch" style:background={COLORS[i % COLORS.length]}></span>{s.name}: {last[i]}</li>
		{/each}
	</ul>
</figure>

<style>
	.chart {
		margin: 0;
		--chart-1: var(--accent);
		--chart-2: var(--listing);
		--chart-3: #6b5bd6;
		--chart-4: #8a6f5c;
	}
	figcaption {
		font-weight: 600;
		margin-bottom: 8px;
	}
	svg {
		width: 100%;
		height: auto;
		display: block;
	}
	.grid {
		stroke: var(--border);
		stroke-width: 1;
	}
	.axis {
		fill: var(--text-2);
		font-size: 11px;
	}
	.legend {
		list-style: none;
		padding: 0;
		margin: 8px 0 0;
		display: flex;
		flex-wrap: wrap;
		gap: 12px;
		font-size: 0.9rem;
	}
	.swatch {
		display: inline-block;
		width: 12px;
		height: 12px;
		border-radius: 2px;
		margin-right: 6px;
		vertical-align: -1px;
	}
</style>
