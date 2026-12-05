<!--
	Mortgage details of a listing (owner, 2026-11-18), under the photos. Collapsed by default: the pane header already
	shows the two mortgage lines (./MortgageLines.svelte). Two columns only: Conventional (no incentive) and
	Conventional + incentive. The other lender offers stay on the Mortgage profile page.
	- Rows: P&I, tax, insurance, HOA, PMI, PITI total and cash to close, each with its source tag.
	- The cash to close of the profile is all in. The down payment is what is left after the closing costs, the
	  prepaids and escrow, the points, plus the credits (cashPlan() of ./calc.ts, the same rule as the server).
	- Tweaks (never stored): the cash to close and the rate. The page recomputes both columns with ./calc.ts.
	- Jumbo or conforming (owner, 2026-11-20): a badge, the FHFA limit, and for a jumbo loan a compare table with
	  the extra down payment that brings the loan to the limit. It uses the conventional column, so a tweak applies.
-->
<script lang="ts">
	import { untrack } from 'svelte';
	import InfoTip from '../admin/InfoTip.svelte';
	import { errorText } from '../api';
	import TempRate from '../components/TempRate.svelte';
	import { date } from '../format';
	import { downFromCash, dollars, HEADROOM_SHOW_PCT, jumboCompare, lines, loanForDown, parseNumber, pct, relativeYears, type Lines, type PlanInputs } from './calc';
	import { getEstimate } from './estimates';
	import type { Column, ListingEstimate } from './types';

	let { listingId }: { listingId: number } = $props();

	let open = $state(false);
	let est = $state<ListingEstimate | null>(null);
	let error = $state('');
	let cashText = $state('');
	let rateText = $state('');

	$effect(() => {
		const id = listingId;
		untrack(() => {
			est = null;
			error = '';
			cashText = '';
			rateText = '';
		});
		getEstimate(id)
			.then((r) => {
				if (id === listingId) est = r;
			})
			.catch((err) => {
				if (id === listingId) error = errorText(err);
			});
	});

	const cashTweak = $derived(parseNumber(cashText, 0, 100_000_000));
	const rateTweak = $derived(parseNumber(rateText, 0.001, 19.999));

	interface View {
		key: 'conventional' | 'incentive';
		title: string;
		rateText: string;
		rate: number;
		monthly: Lines;
		/** The real cost after a temporary rate. */
		long: Lines | null;
		longNote: string;
		explain: string | null;
		tag: string;
		years: { label: string; rate: number; total: number }[];
		loan: number;
		down: number;
		cashTotal: number;
		cashTip: string;
		short: number;
	}

	function cashTip(c: Column['cash_to_close'], down: number, total: number): string {
		return [
			`Down payment ${dollars(down)}`,
			`closing costs ${dollars(c.closing_costs)}`,
			`prepaids and escrow ${dollars(c.prepaids)}`,
			`points ${dollars(c.points_cost)}`,
			`credits −${dollars(c.credits)}`,
			`= ${dollars(total)}. Your cash to close is all in. Estimate.`
		].join(', ');
	}

	function column(key: View['key'], c: Column, rate: number, inputs: PlanInputs): Omit<View, 'title' | 'rateText' | 'long' | 'longNote' | 'explain' | 'tag' | 'years'> {
		const b = est!.basis;
		const cash = cashTweak ?? b.cash ?? null;
		const tweaked = cashTweak !== null || rateTweak !== null;
		const down = cash !== null && tweaked ? downFromCash(cash, b, inputs).down : c.down_payment;
		const plan = cash !== null && tweaked ? downFromCash(cash, b, inputs).plan : null;
		const loan = loanForDown(b, down);
		const cc = plan ? { ...c.cash_to_close, points_cost: plan.points_cost, short_usd: plan.short_usd } : c.cash_to_close;
		const total = down + cc.closing_costs + cc.prepaids + cc.points_cost - cc.credits;
		return { key, rate, monthly: lines(b, loan, rate), loan: loan.loan_amount, down, cashTotal: Math.max(total, down), cashTip: cashTip(cc, down, Math.max(total, down)), short: cc.short_usd };
	}

	const views = $derived.by((): View[] => {
		if (!est) return [];
		const out: View[] = [];
		const conv = est.conventional;
		const base = rateTweak ?? conv?.rate_pct ?? null;
		if (conv && base !== null) {
			out.push({ ...column('conventional', conv, base, conv.plan_inputs), title: 'Conventional', rateText: pct(base), long: null, longNote: '', explain: null, tag: '', years: [] });
		}
		const inc = est.incentive;
		if (inc) {
			const b = est.basis;
			if (inc.kind === 'relative_buydown' && base !== null) {
				const rows = relativeYears(base, inc.steps);
				const col = column('incentive', inc, rows[0].rate, inc.plan_inputs);
				const loan = loanForDown(b, col.down);
				const years = rows.map((y) => ({ label: `Yr ${y.year}`, rate: y.rate, total: lines(b, loan, y.rate).total }));
				const explain = rateTweak === null ? inc.explain : `Temporary discounted rate below your rate (${pct(base)}). Source: ${inc.source}.`;
				out.push({ ...col, title: '+ incentive', rateText: `${pct(rows[0].rate)} yr 1`, long: lines(b, loan, base), longNote: `from yr ${rows[rows.length - 1].year.replace('+', '')}`, explain, tag: 'temp', years });
			} else if (inc.kind === 'advertised_rate') {
				const col = column('incentive', inc, inc.rate_pct, inc.plan_inputs);
				const loan = loanForDown(b, col.down);
				out.push({ ...col, title: '+ incentive', rateText: pct(inc.rate_pct), long: base !== null ? lines(b, loan, base) : null, longNote: 'at market', explain: inc.explain, tag: 'teaser', years: [] });
			} else {
				out.push({ ...column('incentive', inc, inc.rate_pct, inc.plan_inputs), title: '+ incentive', rateText: pct(inc.rate_pct), long: null, longNote: '', explain: null, tag: '', years: [] });
			}
		}
		return out;
	});

	const ROWS: [keyof Lines, string][] = [
		['principal_interest', 'P&I'],
		['tax', 'Tax'],
		['insurance', 'Insurance'],
		['hoa', 'HOA'],
		['pmi', 'PMI / MI']
	];

	/** Short source tag of a line and its tooltip. */
	function lineSource(key: keyof Lines): { tag: string; note: string } | null {
		if (!est) return null;
		if (key === 'tax') return { tag: est.tax.source.replace('listing tax ', 'listing '), note: `Tax ${dollars(est.tax.annual)} a year, ${est.tax.rate_pct}% of the price. Source: ${est.tax.source}. Your profile value applies only when the listing has none.` };
		if (key === 'insurance') return { tag: est.insurance.source, note: `Insurance ${dollars(est.insurance.annual)} a year. Source: ${est.insurance.source}. Your profile value applies only when the listing has none.` };
		if (key === 'hoa') return { tag: est.hoa.known ? 'listing' : 'not given', note: est.hoa.known ? 'HOA from the listing.' : 'The listing gives no HOA fee.' };
		if (key === 'pmi') return { tag: est.loan_type === 'conventional' ? 'above 80% LTV' : est.loan_type.toUpperCase(), note: 'Mortgage insurance: PMI above 80 % LTV for a conventional loan, the MIP of FHA. Estimate.' };
		if (key === 'principal_interest') return { tag: `${est.term_years} yr`, note: `Principal and interest of a ${est.term_years}-year fixed loan.` };
		return null;
	}

	const headline = $derived(views.length ? `${dollars(views[0].monthly.total)}/mo` : '');

	const conf = $derived(est?.conforming ?? null);
	const convView = $derived(views.find((v) => v.key === 'conventional') ?? null);

	/** Jumbo or conforming at the down payment of the conventional column (a cash tweak applies). */
	const limitInfo = $derived.by(() => {
		if (!est || !conf) return null;
		const base = est.price - (convView?.down ?? est.down_payment);
		const jumbo = base > conf.limit;
		const headroom = Math.max(conf.limit - base, 0);
		return { jumbo, headroom, showHeadroom: !jumbo && headroom <= (conf.limit * HEADROOM_SHOW_PCT) / 100 };
	});

	/**
	 * The jumbo compare. The rate of the conventional column is a jumbo rate only when the server priced a jumbo
	 * loan. Then the conforming rate is that rate minus the spread. Else both sides use the same rate.
	 */
	const spread = $derived(est?.rate_type === 'jumbo' ? (conf?.spread_pct ?? 0) : 0);
	const compare = $derived(est && conf && convView ? jumboCompare(est.basis, convView.down, convView.rate, conf.limit, spread) : null);
	const compareNote = $derived(
		rateTweak === null && cashTweak === null && conf?.compare
			? conf.compare.conforming.rate_note
			: spread > 0
				? `Jumbo rate minus the spread of ${pct(spread)}`
				: 'Same rate'
	);

	const COMPARE_ROWS: [keyof Lines, string][] = [
		['principal_interest', 'P&I'],
		['pmi', 'PMI / MI']
	];
</script>

<section class="mortgage" data-testid="mortgage-section" data-panel="mortgage">
	<button type="button" class="head" aria-expanded={open} onclick={() => (open = !open)} data-testid="mortgage-toggle">
		<span class="title">Mortgage</span>
		{#if limitInfo?.jumbo}<span class="badge jumbo" data-testid="mortgage-jumbo-badge">Jumbo</span>{/if}
		<span class="sum">{headline}</span>
		<span class="chev" aria-hidden="true">{open ? '▾' : '▸'}</span>
	</button>

	{#if open}
		{#if error}
			<p class="error" role="alert">{error}</p>
		{:else if !est}
			<p class="muted">Loading…</p>
		{:else}
			<div class="tweaks">
				<label>
					<span>Cash to close $</span>
					<input type="text" inputmode="numeric" placeholder={est.basis.cash !== null && est.basis.cash !== undefined ? String(Math.round(est.basis.cash)) : ''} bind:value={cashText} data-testid="mortgage-cash-input" />
				</label>
				<label>
					<span>Rate %</span>
					<input type="text" inputmode="decimal" placeholder={est.note_rate_pct !== null ? String(est.note_rate_pct) : ''} bind:value={rateText} data-testid="mortgage-rate" />
				</label>
				{#if cashText || rateText}
					<button type="button" class="reset" onclick={() => ((cashText = ''), (rateText = ''))}>Reset</button>
				{/if}
				<InfoTip text="Try a cash to close (all in) or a rate here. The profile does not change." />
			</div>

			{#if views.length}
				<div class="scroll">
					<table data-testid="mortgage-table">
						<thead>
							<tr>
								<th></th>
								{#each views as v (v.key)}
									<th data-testid={`mortgage-col-${v.key}`}>
										{v.title}
										<span class="rate">{#if v.explain}<TempRate text={v.rateText} tip={v.explain} tag={v.tag} />{:else}<button type="button" class="tip" data-tip={v.key === 'conventional' ? (est.conventional?.rate_note ?? '') : (est.incentive?.rate_note ?? '')}>{v.rateText}</button>{/if}</span>
									</th>
								{/each}
							</tr>
						</thead>
						<tbody>
							{#each ROWS as [key, label] (key)}
								{@const src = lineSource(key)}
								<tr>
									<th scope="row"><button type="button" class="tip" data-tip={src?.note}>{label}</button>{#if src}<span class="src" data-testid={`mortgage-src-${key}`}>({src.tag})</span>{/if}</th>
									{#each views as v (v.key)}<td>{dollars(v.monthly[key])}</td>{/each}
								</tr>
							{/each}
							<tr class="total">
								<th scope="row">PITI</th>
								{#each views as v (v.key)}
									<td data-testid={`mortgage-total-${v.key}`}>
										{dollars(v.monthly.total)}
										{#if v.long}<span class="long" data-testid={`mortgage-long-${v.key}`}>→ {dollars(v.long.total)} {v.longNote}</span>{/if}
									</td>
								{/each}
							</tr>
							<tr>
								<th scope="row"><button type="button" class="tip" data-tip="Down payment, closing costs, prepaids and escrow, points, minus credits. Hover a value for its parts.">Cash to close</button><span class="src">(all in)</span></th>
								{#each views as v (v.key)}
									<td data-testid={`mortgage-cash-${v.key}`}>
										<button type="button" class="tip" data-tip={v.cashTip}>{dollars(v.cashTotal)}</button>
										{#if v.short > 0}<span class="warn small"> short {dollars(v.short)}</span>{/if}
									</td>
								{/each}
							</tr>
							<tr class="muted small">
								<th scope="row">Down</th>
								{#each views as v (v.key)}<td>{dollars(v.down)}</td>{/each}
							</tr>
						</tbody>
					</table>
				</div>
				{#each views.filter((v) => v.years.length) as v (v.key)}
					<p class="years small" data-testid="mortgage-years">
						{#each v.years as y, i (y.label)}<span>{y.label} {#if i < v.years.length - 1 && v.explain}<TempRate text={pct(y.rate)} tip={v.explain} />{:else}{pct(y.rate)}{/if}: <b>{dollars(y.total)}</b></span>{/each}
					</p>
				{/each}
				{#if est.incentive}
					<p class="muted small" data-testid="mortgage-incentive">{est.incentive.label} · {est.incentive.source}</p>
				{/if}
			{:else}
				<p class="muted">No market rate yet. Enter a rate.</p>
			{/if}

			{#if conf && limitInfo}
				<p class="small limit" data-testid="mortgage-limit">
					<span class="badge" class:jumbo={limitInfo.jumbo}>{limitInfo.jumbo ? 'Jumbo' : 'Conforming'}</span>
					<span>Limit {dollars(conf.limit)} ({conf.limit_year ?? 'custom'})</span>
					{#if limitInfo.showHeadroom}<span class="muted" data-testid="mortgage-headroom">Headroom {dollars(limitInfo.headroom)}</span>{/if}
					<InfoTip text="Conforming loan limit (FHFA baseline, one unit). A conventional loan above it is a jumbo loan with its own rate. Jumbo lenders usually need 10 to 20 % down." />
				</p>
			{/if}
			{#if compare}
				<p class="small sub">Jumbo vs conforming <InfoTip text="Extra down payment that brings the loan to the limit. The difference comes from the smaller loan and the rate. Estimate." /></p>
				<div class="scroll">
					<table data-testid="mortgage-jumbo-table">
						<thead>
							<tr>
								<th></th>
								<th>Jumbo <span class="rate">{pct(compare.jumbo.rate)}</span></th>
								<th>Conforming <span class="rate"><button type="button" class="tip" data-tip={compareNote}>{pct(compare.conforming.rate)}</button></span></th>
							</tr>
						</thead>
						<tbody>
							<tr>
								<th scope="row">Down</th>
								<td>{dollars(compare.jumbo.down)}</td>
								<td>{dollars(compare.conforming.down)} <span class="src" data-testid="mortgage-jumbo-extra">+{dollars(compare.extra)}</span></td>
							</tr>
							<tr>
								<th scope="row">Loan</th>
								<td>{dollars(compare.jumbo.loan.loan_amount)}</td>
								<td>{dollars(compare.conforming.loan.loan_amount)}</td>
							</tr>
							{#each COMPARE_ROWS as [key, label] (key)}
								<tr>
									<th scope="row">{label}</th>
									<td>{dollars(compare.jumbo.monthly[key])}</td>
									<td>{dollars(compare.conforming.monthly[key])}</td>
								</tr>
							{/each}
							<tr class="total">
								<th scope="row">PITI</th>
								<td>{dollars(compare.jumbo.monthly.total)}</td>
								<td>{dollars(compare.conforming.monthly.total)}</td>
							</tr>
							<tr>
								<th scope="row">Difference</th>
								<td></td>
								<td data-testid="mortgage-jumbo-diff">{compare.diff >= 0 ? '−' : '+'}{dollars(Math.abs(compare.diff))}/mo</td>
							</tr>
						</tbody>
					</table>
				</div>
			{/if}

			{#if est.ratios.front_end !== null}
				<p class="small" data-testid="mortgage-dti">DTI {est.ratios.front_end}% / {est.ratios.back_end}% <InfoTip text="Front end: housing over gross income. Back end: housing and debts over gross income. Conventional column, profile cash." /></p>
			{/if}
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
	.src {
		margin-left: 4px;
		font-size: 0.72rem;
		color: var(--text-2);
	}
	.long {
		display: block;
		font-size: 0.75rem;
		font-weight: 400;
		color: var(--text-2);
	}
	.chev {
		color: var(--text-2);
	}
	.badge {
		display: inline-block;
		padding: 0 6px;
		border: 1px solid var(--accent);
		border-radius: 999px;
		color: var(--accent);
		font-size: 0.72rem;
		font-weight: 600;
	}
	.badge.jumbo {
		border-color: var(--warn-text);
		background: var(--warn-bg);
		color: var(--warn-text);
	}
	.limit {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 4px 8px;
		margin: 8px 0 0;
	}
	.sub {
		margin: 8px 0 2px;
		font-weight: 600;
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
	.years {
		display: flex;
		flex-wrap: wrap;
		gap: 4px 12px;
		font-variant-numeric: tabular-nums;
	}
	.warn {
		color: var(--danger);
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
		text-align: inherit;
		cursor: help;
	}
</style>
