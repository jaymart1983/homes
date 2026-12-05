<!--
	"Get rates" of the mortgage page (owner, 2026-11-18). One click asks the worker to fetch the public rate sources
	(scout/scout/core/mortgage_quotes.py). The page polls until the fetch ends. Each source keeps its rows for 6 hours.
	The household estimate is the median of the matched rows. A pin makes one row our market rate.
-->
<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import InfoTip from '../admin/InfoTip.svelte';
	import { api, errorText } from '../api';
	import { date } from '../format';
	import { pct } from './calc';
	import { clearEstimates } from './estimates';
	import type { QuotesView } from './types';

	let { onchange }: { onchange?: () => void } = $props();

	let view = $state<QuotesView | null>(null);
	let error = $state('');
	let busy = $state(false);
	let timer: ReturnType<typeof setTimeout> | null = null;
	let polls = 0;

	const OUTCOME: Record<string, string> = { ok: '', off: 'off', needs_key: 'needs a FRED API key', error: 'no answer' };

	async function load() {
		try {
			view = await api<QuotesView>('/api/mortgage/rates');
			error = '';
		} catch (err) {
			error = errorText(err);
		}
	}

	function poll() {
		if (timer) clearTimeout(timer);
		timer = setTimeout(async () => {
			await load();
			polls += 1;
			if (view?.fetching && polls < 45) poll();
			else {
				busy = false;
				onchange?.();
			}
		}, 2000);
	}

	async function getRates() {
		busy = true;
		error = '';
		try {
			view = await api<QuotesView>('/api/mortgage/rates/fetch', { method: 'POST' });
			polls = 0;
			if (view.fetching) poll();
			else busy = false;
		} catch (err) {
			error = errorText(err);
			busy = false;
		}
	}

	async function pin(id: number | null) {
		try {
			view = await api<QuotesView>('/api/mortgage/rates/pin', { method: 'PUT', body: { quote_id: id } });
			clearEstimates();
			onchange?.();
		} catch (err) {
			error = errorText(err);
		}
	}

	onMount(() => void load());
	onDestroy(() => timer && clearTimeout(timer));

	const fetchedAt = $derived.by(() => {
		const times = (view?.sources ?? []).map((s) => s.status?.fetched_at).filter((t): t is string => !!t);
		return times.length ? times.sort().slice(-1)[0] : null;
	});
</script>

<div class="rates" data-testid="rates-table">
	<div class="bar">
		<button type="button" class="primary" onclick={getRates} disabled={busy} data-testid="get-rates">{busy ? 'Getting rates…' : 'Get rates'}</button>
		{#if view}
			<span class="muted small">
				{view.query.term_years} yr {view.query.loan_type} · {Math.round(view.query.ltv_pct)}% LTV{view.query.credit_band ? ` · credit ${view.query.credit_band}+` : ''}{fetchedAt ? ` · ${new Date(fetchedAt).toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })}` : ''}
			</span>
		{/if}
		<InfoTip text="Public rates for our profile. Lender rows are advertised rates: they assume top credit and can include points. The household estimate is the median of the matched rows. A pin makes one row our market rate. Each source is fetched at most once in 6 hours." />
	</div>
	{#if error}<p class="error" role="alert">{error}</p>{/if}
	{#if view}
		<p data-testid="rates-median">
			{#if view.pinned}
				Pinned: <strong>{pct(view.pinned.rate_pct)}</strong> <span class="muted">{view.pinned.label}</span>
				<button type="button" class="link" onclick={() => pin(null)}>Unpin</button>
			{:else if view.median_pct !== null}
				Household estimate: <strong>{pct(view.median_pct)}</strong> <span class="muted">median of {view.matched} sources</span>
			{/if}
		</p>
		<div class="scroll">
			<table>
				<thead>
					<tr><th>Source</th><th>Product</th><th>Rate</th><th>APR</th><th>Pts</th><th>As of</th><th></th></tr>
				</thead>
				<tbody>
					{#each view.sources as s (s.key)}
						{#if s.rows.length}
							{#each s.rows as q, i (q.id)}
								<tr class:matched={q.matched} data-testid={`rate-row-${s.key}`}>
									<td>{#if i === 0}<span title={s.note}>{s.label}</span>{/if}</td>
									<td title={q.assumptions}>{q.product}</td>
									<td class="num"><strong>{pct(q.rate_pct)}</strong></td>
									<td class="num">{q.apr_pct !== null ? pct(q.apr_pct) : ''}</td>
									<td class="num">{q.points !== null ? q.points : ''}</td>
									<td>{date(q.as_of) ?? ''}</td>
									<td class="acts">
										<!-- An outside source page: a plain link in a new tab. resolve() takes app paths only. -->
										<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
										{#if q.url}<a href={q.url} target="_blank" rel="noopener noreferrer" title="Source page">↗</a>{/if}
										<button type="button" class="link" aria-pressed={view.pinned?.quote_id === q.id} onclick={() => pin(view?.pinned?.quote_id === q.id ? null : q.id)} data-testid="pin-rate">{view.pinned?.quote_id === q.id ? 'Pinned' : 'Pin'}</button>
									</td>
								</tr>
							{/each}
						{:else}
							<tr class="empty" data-testid={`rate-row-${s.key}`}>
								<td><span title={s.note}>{s.label}</span></td>
								<td colspan="6" class="muted">{s.status ? OUTCOME[s.status.outcome] || 'no matching rate' : 'not fetched yet'}</td>
							</tr>
						{/if}
						{#if s.key === 'pennymac'}
							<tr class="hint" data-testid="pennymac-quote"><td></td><td colspan="6"><button type="button" class="link" onclick={() => document.getElementById('m-offers')?.scrollIntoView({ block: 'start' })}>Pennymac (current lender): enter your quote</button></td></tr>
						{/if}
					{/each}
				</tbody>
			</table>
		</div>
	{/if}
</div>

<style>
	.bar {
		display: flex;
		align-items: center;
		flex-wrap: wrap;
		gap: 8px;
	}
	.small {
		font-size: 0.8rem;
	}
	.scroll {
		overflow-x: auto;
	}
	table {
		width: 100%;
		border-collapse: collapse;
		font-size: 0.85rem;
	}
	th,
	td {
		padding: 4px;
		text-align: left;
		border-bottom: 1px solid var(--border);
		vertical-align: top;
	}
	th {
		color: var(--text-2);
		font-weight: 600;
	}
	.num {
		text-align: right;
		font-variant-numeric: tabular-nums;
		white-space: nowrap;
	}
	tr.matched td {
		background: var(--surface-2);
	}
	tr.hint td {
		border-bottom: 1px solid var(--border);
		font-size: 0.8rem;
	}
	.acts {
		white-space: nowrap;
	}
	.acts a {
		margin-right: 6px;
		text-decoration: none;
	}
	.link {
		min-height: 0;
		padding: 0 4px;
		border: 0;
		background: none;
		color: var(--accent);
	}
</style>
