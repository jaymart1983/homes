<!--
	Compare view (PLAN.md section 13.9 row CMP-01, proposal-data-first.md section 9.6).
	1. Area cards: 2 to 4 areas. Rows are measures in groups. Each cell shows the value, the period and the source.
	2. Market trend: one measure for the selected areas by period, from one source. The source is in the title.
	3. Listing history: new, active, average days on market and removed, from core.listing_event.
	4. Same budget: active listings in a price range for each area.
	The MCP tools compare_areas and get_market_trend return the same numbers (one service function).
	Values show as Svelte text. The view loads no outside resource.
	The page shows headers, labels, buttons and short values only (CLAUDE.md section 8).
	The notes and the source attribution are in the tooltips of the info marks.
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { api, errorText } from '../../lib/api';
	import Info from '../../lib/plan/Info.svelte';
	import LineChart from './LineChart.svelte';
	import {
		MARKET_MEASURES,
		areasFromQuery,
		valueText,
		type AreaOption,
		type Budget,
		type Cards,
		type ListingTrend,
		type MarketTrend
	} from './compare';

	let options = $state<AreaOption[]>([]);
	let selected = $state<string[]>([]);
	let cards = $state<Cards | null>(null);
	let error = $state('');
	let loading = $state(false);

	let measure = $state('median_list_price');
	let source = $state('');
	let months = $state(60);
	let trend = $state<MarketTrend | null>(null);

	let historyMetric = $state<'listing_active' | 'listing_new' | 'listing_avg_dom' | 'listing_removed'>('listing_active');
	let days = $state(90);
	let bucket = $state<'day' | 'week' | 'month'>('day');
	let history = $state<ListingTrend | null>(null);

	let minPrice = $state(400000);
	let maxPrice = $state(800000);
	let beds = $state<number | null>(3);
	let budget = $state<Budget | null>(null);

	const query = $derived(`areas=${encodeURIComponent(selected.filter(Boolean).join(','))}`);
	const regionNames: Record<string, string> = { boise: 'Boise area', utah: 'Utah' };

	onMount(async () => {
		try {
			const r = await api<{ areas: AreaOption[]; default: string[] }>('/api/compare/areas');
			options = r.areas;
			const fromUrl = areasFromQuery(window.location.search).filter((s) => r.areas.some((a) => a.slug === s));
			selected = fromUrl.length >= 1 ? fromUrl : [...r.default];
			if (selected.length < 2) selected = [...selected, ''];
			await refresh();
		} catch (err) {
			error = errorText(err);
		}
	});

	async function refresh() {
		const chosen = selected.filter(Boolean);
		if (chosen.length < 1) return;
		loading = true;
		error = '';
		try {
			const url = new URL(window.location.href);
			url.searchParams.set('areas', chosen.join(','));
			history_replace(url);
			[cards, trend, history] = await Promise.all([
				api<Cards>(`/api/compare?${query}`),
				loadTrend(),
				loadHistory()
			]);
		} catch (err) {
			error = errorText(err);
		} finally {
			loading = false;
		}
	}

	function history_replace(url: URL) {
		window.history.replaceState(window.history.state, '', url);
	}

	async function loadTrend(): Promise<MarketTrend> {
		const src = source ? `&source=${encodeURIComponent(source)}` : '';
		return api<MarketTrend>(`/api/compare/trend?${query}&measure=${measure}&months=${months}${src}`);
	}

	async function loadHistory(): Promise<ListingTrend> {
		return api<ListingTrend>(`/api/compare/listing-trend?${query}&days=${days}&bucket=${bucket}`);
	}

	async function changeTrend() {
		try {
			trend = await loadTrend();
		} catch (err) {
			error = errorText(err);
		}
	}

	async function changeHistory() {
		try {
			history = await loadHistory();
		} catch (err) {
			error = errorText(err);
		}
	}

	async function loadBudget() {
		try {
			const b = beds === null ? '' : `&beds=${beds}`;
			budget = await api<Budget>(`/api/compare/budget?${query}&min_price=${minPrice}&max_price=${maxPrice}${b}`);
		} catch (err) {
			error = errorText(err);
		}
	}

	function addArea() {
		if (selected.length < 4) selected = [...selected, ''];
	}

	function removeArea(i: number) {
		selected = selected.filter((_, j) => j !== i);
	}

	function areaName(slug: string): string {
		return options.find((a) => a.slug === slug)?.name ?? slug;
	}

	const historyLabel = $derived(history?.metrics.find((m) => m.key === historyMetric)?.label ?? '');
	const historyUnit = $derived(history?.metrics.find((m) => m.key === historyMetric)?.unit ?? '');
	// Tooltip texts of the info marks. The API gives the notes and the source attribution.
	const cardsInfo = $derived((cards?.notes ?? []).join(' '));
	const trendInfo = $derived(trend?.source?.attribution ?? '');
	const historyInfo = $derived(
		history ? [...history.notes, history.source.attribution ?? ''].filter(Boolean).join(' ') : ''
	);
</script>

<svelte:head><title>Compare · Scout Guide</title></svelte:head>

<main class="page wide">
	<h1 class="head">
		Compare areas
		{#if cardsInfo}<Info text={cardsInfo} />{/if}
	</h1>

	<section class="card" aria-label="Areas">
		<div class="pickers">
			{#each Array.from(selected.keys()) as i (i)}
				<div class="picker">
					<label for="area-{i}">Area {i + 1}</label>
					<div class="row">
						<select id="area-{i}" bind:value={selected[i]}>
							<option value="">Select an area</option>
							{#each ['boise', 'utah'] as region (region)}
								<optgroup label={regionNames[region]}>
									{#each options.filter((a) => a.region === region) as a (a.slug)}
										<option value={a.slug}>{a.name} ({a.kind})</option>
									{/each}
								</optgroup>
							{/each}
						</select>
						{#if selected.length > 2}
							<button type="button" aria-label="Remove area {i + 1}" onclick={() => removeArea(i)}>✕</button>
						{/if}
					</div>
				</div>
			{/each}
		</div>
		<div class="actions">
			{#if selected.length < 4}
				<button type="button" onclick={addArea}>Add area</button>
			{/if}
			<button type="button" class="primary" onclick={refresh} disabled={loading}>
				{loading ? 'Loading…' : 'Compare'}
			</button>
		</div>
	</section>

	{#if error}
		<p class="error" role="alert">{error}</p>
	{/if}

	{#if cards}
		{#each cards.groups as group (group.key)}
			<section class="card">
				<h2>{group.label}</h2>
				{#if group.rows.length === 0}
					<p class="muted">No data yet for this group.</p>
				{:else}
					<div class="table-wrap">
						<table>
							<thead>
								<tr>
									<th scope="col">Measure</th>
									{#each cards.areas as a (a.slug)}
										<th scope="col">{a.name}</th>
									{/each}
								</tr>
							</thead>
							<tbody>
								{#each group.rows as row (row.measure + row.source.slug)}
									<tr>
										<th scope="row">
											{row.label}
											<span class="src">{row.source.name}</span>
										</th>
										{#each row.cells as cell (cell.area)}
											<td>
												<span class="value">{valueText(cell.value, row.unit)}</span>
												{#if cell.value !== null}
													<span class="meta">{cell.period}</span>
													<span class="meta">{cell.source}</span>
													{#if cell.from_area}
														<span class="meta parent">Value of {cell.from_area}</span>
													{/if}
												{/if}
											</td>
										{/each}
									</tr>
								{/each}
							</tbody>
						</table>
					</div>
				{/if}
			</section>
		{/each}
	{/if}

	{#if trend}
		<section class="card">
			<h2 class="head">
				Market trend
				{#if trendInfo}<Info text={trendInfo} />{/if}
			</h2>
			<div class="controls">
				<div>
					<label for="measure">Measure</label>
					<select id="measure" bind:value={measure} onchange={() => { source = ''; changeTrend(); }}>
						{#each MARKET_MEASURES as m (m.key)}
							<option value={m.key}>{m.label}</option>
						{/each}
					</select>
				</div>
				<div>
					<label for="source">Source</label>
					<select id="source" bind:value={source} onchange={changeTrend}>
						<option value="">First source with data</option>
						{#each trend.sources_available as s (s)}
							<option value={s}>{s}</option>
						{/each}
					</select>
				</div>
				<div>
					<label for="months">Months</label>
					<select id="months" bind:value={months} onchange={changeTrend}>
						{#each [12, 24, 60, 120] as n (n)}
							<option value={n}>{n}</option>
						{/each}
					</select>
				</div>
			</div>
			<LineChart
				title={trend.source ? `${trend.label} · ${trend.source.name}` : trend.label}
				unit={trend.unit}
				series={trend.series.map((s) => ({
					name: s.name,
					points: s.points.map((p) => ({ x: p.period_start, y: p.value }))
				}))}
			/>
		</section>
	{/if}

	{#if history}
		<section class="card">
			<h2 class="head">
				Listing history
				{#if historyInfo}<Info text={historyInfo} />{/if}
			</h2>
			<div class="controls">
				<div>
					<label for="hmetric">Series</label>
					<select id="hmetric" bind:value={historyMetric}>
						{#each history.metrics as m (m.key)}
							<option value={m.key}>{m.label}</option>
						{/each}
					</select>
				</div>
				<div>
					<label for="days">Days</label>
					<select id="days" bind:value={days} onchange={changeHistory}>
						{#each [30, 90, 180, 365, 730] as n (n)}
							<option value={n}>{n}</option>
						{/each}
					</select>
				</div>
				<div>
					<label for="bucket">Step</label>
					<select id="bucket" bind:value={bucket} onchange={changeHistory}>
						<option value="day">Day</option>
						<option value="week">Week</option>
						<option value="month">Month</option>
					</select>
				</div>
			</div>
			<LineChart
				title={`${historyLabel} · ${history.source.name}`}
				unit={historyUnit}
				series={history.series.map((s) => ({
					name: s.name,
					points: s.points.map((p) => ({ x: p.start, y: p[historyMetric] as number | null }))
				}))}
			/>
			{#if history.history_start}
				<p class="meta">From {history.history_start}</p>
			{/if}
		</section>
	{/if}

	{#if cards}
		<section class="card">
			<h2 class="head">
				Same budget
				{#if budget?.source.attribution}<Info text={budget.source.attribution} />{/if}
			</h2>
			<div class="controls">
				<div>
					<label for="minp">Lowest price (USD)</label>
					<input id="minp" type="number" min="0" step="10000" bind:value={minPrice} />
				</div>
				<div>
					<label for="maxp">Highest price (USD)</label>
					<input id="maxp" type="number" min="0" step="10000" bind:value={maxPrice} />
				</div>
				<div>
					<label for="beds">Bedrooms or more</label>
					<select id="beds" bind:value={beds}>
						<option value={null}>Any</option>
						{#each [1, 2, 3, 4, 5] as n (n)}
							<option value={n}>{n}</option>
						{/each}
					</select>
				</div>
			</div>
			<div class="actions">
				<button type="button" class="primary" onclick={loadBudget}>Show listings</button>
			</div>
			{#if budget}
				<div class="budget">
					{#each budget.areas as b (b.area)}
						<div class="budget-area">
							<h3>{b.name}</h3>
							<p>
								{b.active_count} active listings · median {valueText(b.median_price, 'USD')} ·
								median {valueText(b.median_sqft, 'sq ft')}
							</p>
							<ul>
								{#each b.samples as s (s.id)}
									<li>
										{s.address_line}{s.city ? `, ${s.city}` : ''} · {valueText(s.list_price, 'USD')} ·
										{s.beds ?? '?'} bd · {s.sqft ?? '?'} sq ft
									</li>
								{/each}
							</ul>
						</div>
					{/each}
				</div>
			{/if}
		</section>
	{/if}

	{#if !cards && !error}
		<p class="muted">Loading {selected.filter(Boolean).map(areaName).join(' and ')}…</p>
	{/if}
</main>

<style>
	.wide {
		max-width: 1100px;
	}
	.pickers {
		display: grid;
		grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
		gap: 8px 16px;
	}
	.row {
		display: flex;
		gap: 8px;
	}
	.actions {
		display: flex;
		gap: 8px;
		justify-content: flex-end;
		margin-top: 12px;
	}
	.controls {
		display: grid;
		grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
		gap: 0 16px;
		margin-bottom: 12px;
	}
	.table-wrap {
		overflow-x: auto;
	}
	table {
		width: 100%;
		border-collapse: collapse;
		font-size: 0.95rem;
	}
	th,
	td {
		text-align: left;
		vertical-align: top;
		padding: 8px;
		border-top: 1px solid var(--border);
	}
	thead th {
		border-top: none;
		color: var(--text-2);
		font-weight: 600;
	}
	tbody th {
		font-weight: 500;
		min-width: 160px;
	}
	.src,
	.meta {
		display: block;
		font-size: 0.8rem;
		color: var(--text-2);
	}
	.parent {
		font-style: italic;
	}
	.value {
		font-weight: 600;
	}
	.error {
		color: var(--danger);
	}
	.head {
		display: flex;
		align-items: center;
		gap: 8px;
	}
	.budget {
		display: grid;
		grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
		gap: 16px;
	}
	.budget ul {
		padding-left: 18px;
		margin: 0;
		font-size: 0.9rem;
	}
</style>
