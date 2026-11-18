<!--
	Monthly cost of a listing (owner, 2026-11-18). Collapsed by default. The first open loads
	GET /api/mortgage/listings/{id}: the household defaults at the market rate estimate, at each lender offer and with
	each known financing incentive. Down payment and rate tweaks recompute on the page (./calc.ts). A tweak is never stored.
-->
<script lang="ts">
	import { untrack } from 'svelte';
	import InfoTip from '../admin/InfoTip.svelte';
	import { api, errorText } from '../api';
	import { date } from '../format';
	import { buydownYears, dollars, lines, loanFor, parseNumber, pct, type Lines } from './calc';
	import type { Incentive, ListingEstimate } from './types';

	let { listingId }: { listingId: number } = $props();

	let open = $state(false);
	let est = $state<ListingEstimate | null>(null);
	let error = $state('');
	let downText = $state('');
	let rateText = $state('');
	let loadedFor = 0;

	$effect(() => {
		void listingId;
		est = null;
		error = '';
		downText = '';
		rateText = '';
		loadedFor = 0;
		if (untrack(() => open)) void load();
	});

	async function load() {
		const id = listingId;
		if (loadedFor === id) return;
		loadedFor = id;
		try {
			const r = await api<ListingEstimate>(`/api/mortgage/listings/${id}`);
			if (id === listingId) est = r;
		} catch (err) {
			if (id === listingId) error = errorText(err);
			loadedFor = 0;
		}
	}

	function toggle() {
		open = !open;
		if (open) void load();
	}

	const downPct = $derived(parseNumber(downText, 0, 100));
	const ratePct = $derived(parseNumber(rateText, 0.001, 19.999));

	interface Column {
		key: string;
		label: string;
		rate: number;
		monthly: Lines;
		note?: string;
	}

	const view = $derived.by(() => {
		if (!est) return null;
		const loan = loanFor(est.basis, downPct ?? est.down_pct);
		const cols: Column[] = [];
		if (ratePct !== null) cols.push({ key: 'custom', label: 'Your rate', rate: ratePct, monthly: lines(est.basis, loan, ratePct) });
		for (const s of est.scenarios) {
			const note = s.key === 'market' && est.market ? `${est.market.label}, ${date(est.market.as_of) ?? ''}` : s.lock_expires ? `Lock to ${date(s.lock_expires)}` : undefined;
			cols.push({ key: s.key, label: s.key === 'market' ? 'Market' : s.label, rate: s.rate_pct, monthly: lines(est.basis, loan, s.rate_pct), note });
		}
		const noteRate = ratePct ?? est.note_rate_pct;
		const incentives = est.incentives.map((inc) => incentiveRows(inc, noteRate, loan));
		return { loan, cols, incentives, noteRate };
	});

	function incentiveRows(inc: Incentive, noteRate: number | null, loan: ReturnType<typeof loanFor>) {
		if (!est) return { inc, rows: [] as { label: string; rate: number; total: number }[] };
		const basis = est.basis;
		if (inc.kind === 'temporary_buydown' && inc.schedule && noteRate !== null) {
			return { inc, rows: buydownYears(noteRate, inc.schedule).map((y) => ({ label: `Year ${y.year}`, rate: y.rate, total: lines(basis, loan, y.rate).total })) };
		}
		if ((inc.kind === 'permanent_buydown' || inc.kind === 'advertised_rate') && inc.rate_pct !== null) {
			return { inc, rows: [{ label: 'Effective', rate: inc.rate_pct, total: lines(basis, loan, inc.rate_pct).total }] };
		}
		if (inc.kind === 'seller_credit' && inc.credit_usd && noteRate !== null && loan.base_loan > 0) {
			// The credit buys points: 1 point is 1 % of the loan and lowers the rate by 0.25 (rule of thumb).
			const rate = Math.max(noteRate - (inc.credit_usd / loan.base_loan) * 100 * 0.25, 0);
			return { inc, rows: [{ label: 'As points', rate: Math.round(rate * 1000) / 1000, total: lines(basis, loan, rate).total }] };
		}
		return { inc, rows: [] };
	}

	const ROWS: [keyof Lines, string][] = [
		['principal_interest', 'Principal + interest'],
		['tax', 'Tax'],
		['insurance', 'Insurance'],
		['hoa', 'HOA'],
		['pmi', 'PMI / MI']
	];

	const SOURCE: Record<string, string> = { description: 'description', photo: 'photo', research: 'research' };
	const headline = $derived(view && view.cols.length ? `${dollars(view.cols[0].monthly.total)}/mo` : '');
	const cashHelp = $derived(
		est
			? `Down ${dollars(view?.loan.down_payment ?? est.down_payment)} + closing costs ${dollars(est.cash_to_close.closing_costs)} + points ${dollars(est.cash_to_close.points_cost)} − credits ${dollars(est.cash_to_close.credits)}. Estimate.`
			: ''
	);
	const cashTotal = $derived(est && view ? est.cash_to_close.total - est.cash_to_close.down_payment + view.loan.down_payment : 0);
</script>

<section class="mortgage" data-testid="mortgage-section" data-panel="mortgage">
	<button type="button" class="head" aria-expanded={open} onclick={toggle} data-testid="mortgage-toggle">
		<span class="title">Monthly cost</span>
		<span class="sum">{headline}</span>
		<span class="chev" aria-hidden="true">{open ? '▾' : '▸'}</span>
	</button>

	{#if open}
		{#if error}
			<p class="error" role="alert">{error}</p>
		{:else if !est || !view}
			<p class="muted">Loading…</p>
		{:else}
			<div class="tweaks">
				<label>
					<span>Down %</span>
					<input type="text" inputmode="decimal" placeholder={String(est.down_pct)} bind:value={downText} data-testid="mortgage-down" />
				</label>
				<label>
					<span>Rate %</span>
					<input type="text" inputmode="decimal" placeholder={est.note_rate_pct !== null ? String(est.note_rate_pct) : ''} bind:value={rateText} data-testid="mortgage-rate" />
				</label>
				{#if downText || rateText}
					<button type="button" class="reset" onclick={() => ((downText = ''), (rateText = ''))}>Reset</button>
				{/if}
				<InfoTip text="Try a down payment or a rate here. The profile does not change." />
			</div>
			<p class="muted small" data-testid="mortgage-loan">
				{dollars(view.loan.loan_amount)} loan · {view.loan.down_pct}% down · {est.term_years} yr {est.rate_type === 'jumbo' ? 'jumbo' : est.loan_type === 'conventional' ? 'conventional' : est.loan_type.toUpperCase()}
			</p>

			{#if view.cols.length}
				<div class="scroll">
					<table data-testid="mortgage-table">
						<thead>
							<tr>
								<th></th>
								{#each view.cols as c (c.key)}
									<th title={c.note}>{c.label}<span class="rate">{pct(c.rate)}</span></th>
								{/each}
							</tr>
						</thead>
						<tbody>
							{#each ROWS as [key, label] (key)}
								<tr>
									<th scope="row">{label}</th>
									{#each view.cols as c (c.key)}<td>{dollars(c.monthly[key])}</td>{/each}
								</tr>
							{/each}
							<tr class="total">
								<th scope="row">Total</th>
								{#each view.cols as c (c.key)}<td data-testid={`mortgage-total-${c.key}`}>{dollars(c.monthly.total)}</td>{/each}
							</tr>
						</tbody>
					</table>
				</div>
			{:else}
				<p class="muted">No market rate yet. Enter a rate.</p>
			{/if}

			{#if view.incentives.length}
				<h4>Financing incentives</h4>
				<ul class="incentives">
					{#each view.incentives as { inc, rows }, i (inc.id ?? i)}
						<li data-testid="mortgage-incentive">
							<strong>{inc.label}</strong>
							<span class="muted small">
								{SOURCE[inc.source] ?? inc.source}{inc.source_ref ? ` · ${inc.source_ref}` : ''}{inc.expires_on ? ` · until ${date(inc.expires_on)}` : ''}
							</span>
							{#if inc.conditions || inc.lender}<span class="small">{[inc.lender, inc.conditions].filter(Boolean).join(' · ')}</span>{/if}
							{#if rows.length}
								<span class="years">
									{#each rows as r (r.label)}<span>{r.label} {pct(r.rate)}: <b>{dollars(r.total)}</b></span>{/each}
								</span>
							{/if}
						</li>
					{/each}
				</ul>
			{/if}

			<dl class="facts">
				<dt>Cash to close <InfoTip text={cashHelp} /></dt>
				<dd data-testid="mortgage-cash">
					{dollars(cashTotal)}{#if est.cash_available !== null}<span class={est.cash_available >= cashTotal ? 'ok' : 'warn'}> · {est.cash_available >= cashTotal ? 'covered' : `short ${dollars(cashTotal - est.cash_available)}`}</span>{/if}
				</dd>
				{#if est.ratios.front_end !== null}
					<dt>DTI <InfoTip text="Front end: housing over gross income. Back end: housing and debts over gross income. At the first column, with the default down payment." /></dt>
					<dd data-testid="mortgage-dti">{est.ratios.front_end}% / {est.ratios.back_end}%</dd>
				{/if}
				<dt>Tax</dt>
				<dd>{dollars(est.tax.annual)}/yr · {est.tax.rate_pct}% {est.tax.source}</dd>
				<dt>Insurance</dt>
				<dd>{dollars(est.insurance.annual)}/yr · {est.insurance.source}</dd>
				{#if !est.hoa.known}<dt>HOA</dt><dd class="muted">Not given</dd>{/if}
			</dl>
			<p class="muted small" data-testid="mortgage-source">
				{est.market ? `${est.market.label}, ${date(est.market.as_of) ?? 'date unknown'}${est.market.stale ? ' (old)' : ''}.` : 'No market rate yet.'}
				Estimate, not a loan offer.{est.profile_set ? '' : ' Defaults: set them in Profile > Mortgage.'}
			</p>
			{#each est.notes as n (n)}<p class="note small">{n}</p>{/each}
		{/if}
	{/if}
</section>

<style>
	.mortgage {
		margin: 16px 0 6px;
		border-top: 1px solid var(--border);
	}
	.head {
		width: 100%;
		display: flex;
		align-items: center;
		gap: 8px;
		padding: 0;
		border: 0;
		background: none;
		text-align: left;
	}
	.title {
		font-weight: 600;
	}
	.sum {
		margin-left: auto;
		font-variant-numeric: tabular-nums;
		font-weight: 600;
	}
	.chev {
		color: var(--text-2);
	}
	.tweaks {
		display: flex;
		align-items: flex-end;
		gap: 8px;
	}
	.tweaks label {
		margin: 0;
		flex: 1;
		min-width: 0;
	}
	.tweaks label span {
		display: block;
		font-size: 0.8rem;
	}
	.reset {
		padding: 0 10px;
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
		font-variant-numeric: tabular-nums;
	}
	th,
	td {
		padding: 3px 4px;
		text-align: right;
		white-space: nowrap;
	}
	th[scope='row'] {
		text-align: left;
		font-weight: 400;
		color: var(--text-2);
	}
	thead th {
		vertical-align: bottom;
		font-weight: 600;
		max-width: 110px;
		overflow: hidden;
		text-overflow: ellipsis;
	}
	.rate {
		display: block;
		font-weight: 400;
		color: var(--text-2);
	}
	.total td,
	.total th {
		border-top: 1px solid var(--border);
		font-weight: 700;
		color: var(--text);
	}
	h4 {
		font-size: 0.95rem;
		margin: 12px 0 4px;
	}
	.incentives {
		list-style: none;
		padding: 0;
		margin: 0;
		font-size: 0.9rem;
	}
	.incentives li {
		display: flex;
		flex-direction: column;
		gap: 2px;
		padding: 6px 0;
		border-bottom: 1px solid var(--border);
	}
	.years {
		display: flex;
		flex-wrap: wrap;
		gap: 4px 12px;
		font-variant-numeric: tabular-nums;
	}
	.facts {
		display: grid;
		grid-template-columns: max-content 1fr;
		gap: 4px 12px;
		font-size: 0.9rem;
		margin: 10px 0 4px;
	}
	.facts dt {
		color: var(--text-2);
	}
	.facts dd {
		margin: 0;
	}
	.ok {
		color: var(--text-2);
	}
	.warn {
		color: var(--danger);
	}
</style>
