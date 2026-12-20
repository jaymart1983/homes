<!--
	Mortgage profile of the household (owner, 2026-11-18): one profile for both users. OK saves it and goes back to
	the map. Cancel goes back with no change. Only the app reads this profile. No AI sees it (scout/scout/api/mortgage.py).
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import InfoTip from '../../lib/admin/InfoTip.svelte';
	import { api, errorText } from '../../lib/api';
	import NumberField from '../../lib/components/NumberField.svelte';
	import { date } from '../../lib/format';
	import { monthlyIncome, parseNumber, pct, ratio } from '../../lib/mortgage/calc';
	import { clearEstimates } from '../../lib/mortgage/estimates';
	import RatesTable from '../../lib/mortgage/RatesTable.svelte';
	import { EMPTY_PROFILE, type Offer, type Profile, type ProfileView } from '../../lib/mortgage/types';
	import { session } from '../../lib/session.svelte';
	import ShareButton from '../../lib/sharing/ShareButton.svelte';
	import { pageFrame } from '../../lib/shell/frame.svelte';

	interface OfferRow {
		kind: 'fixed' | 'relative_buydown';
		/** Points below the market estimate in year 1, 2 and 3 of a temporary buydown. */
		s1: string;
		s2: string;
		s3: string;
		lender: string;
		rate: string;
		apr: string;
		points: string;
		credits: number | null;
		lockDays: string;
		lockExpires: string;
		fees: number | null;
		notes: string;
	}

	let loaded = $state(false);
	let loadError = $state('');
	let view = $state<ProfileView | null>(null);
	let selectedOwnerId = $state<number | null>(null);
	let p = $state<Profile>({ ...EMPTY_PROFILE });
	// Text of the decimal fields. Each one is parsed at OK.
	let t = $state({ score1: '', score2: '', downPct: '20', points: '0', pmi: '', taxSlco: '', taxUtah: '', taxOther: '', closing: '3' });
	let offers = $state<OfferRow[]>([]);

	const str = (n: number | null | undefined) => (n === null || n === undefined ? '' : String(n));

	function profileUrl(ownerId: number | null = selectedOwnerId): string {
		return ownerId !== null ? `/api/mortgage/profile?owner_id=${ownerId}` : '/api/mortgage/profile';
	}

	function fill(v: ProfileView) {
		view = v;
		if (v.owner_user_id !== undefined) selectedOwnerId = v.owner_user_id;
		p = { ...EMPTY_PROFILE, ...(v.profile ?? {}) };
		t = {
			score1: str(p.borrower1_score),
			score2: str(p.borrower2_score),
			downPct: str(p.down_pct),
			points: str(p.points_max),
			pmi: str(p.pmi_rate_pct),
			taxSlco: str(p.tax_rate_slco_pct),
			taxUtah: str(p.tax_rate_utah_pct),
			taxOther: str(p.tax_rate_other_pct),
			closing: str(p.closing_cost_pct)
		};
		offers = v.offers.map((o) => ({
			kind: o.kind ?? 'fixed',
			s1: str(o.steps?.[0]),
			s2: str(o.steps?.[1]),
			s3: str(o.steps?.[2]),
			lender: o.lender,
			rate: str(o.rate_pct),
			apr: str(o.apr_pct),
			points: str(o.points),
			credits: o.lender_credits || null,
			lockDays: str(o.lock_days),
			lockExpires: o.lock_expires ?? '',
			fees: o.fees || null,
			notes: o.notes
		}));
	}

	async function loadProfile(ownerId: number | null = null) {
		loaded = false;
		loadError = '';
		try {
			fill(await api<ProfileView>(profileUrl(ownerId)));
		} catch (err) {
			loadError = errorText(err);
		} finally {
			loaded = true;
		}
	}

	onMount(() => {
		pageFrame.onok = save;
		void loadProfile(null);
	});

	/** Read the market line again after Get rates or a pin. The form fields stay as they are. */
	async function refreshMarket() {
		try {
			const v = await api<ProfileView>(profileUrl());
			if (view) view.market = v.market;
		} catch {
			// The line keeps the old rate.
		}
	}

	/** Parse a field. Empty gives null. A bad value throws, so the frame shows the error and stays. */
	function num(text: string, label: string, min: number, max: number): number | null {
		if (!text.trim()) return null;
		const n = parseNumber(text, min, max);
		if (n === null) throw new Error(`${label}: enter a number from ${min} to ${max}.`);
		return n;
	}

	function whole(text: string, label: string, min: number, max: number): number | null {
		const n = num(text, label, min, max);
		if (n !== null && !Number.isInteger(n)) throw new Error(`${label}: enter a whole number.`);
		return n;
	}

	function body(): { profile: Profile; offers: Offer[] } {
		const profile: Profile = {
			...p,
			borrower1_score: whole(t.score1, 'Credit score 1', 300, 850),
			borrower2_score: whole(t.score2, 'Credit score 2', 300, 850),
			down_pct: num(t.downPct, 'Down %', 0, 100),
			points_max: num(t.points, 'Points', 0, 4) ?? 0,
			pmi_rate_pct: num(t.pmi, 'PMI rate', 0, 5),
			tax_rate_slco_pct: num(t.taxSlco, 'Salt Lake County tax', 0, 5),
			tax_rate_utah_pct: num(t.taxUtah, 'Utah County tax', 0, 5),
			tax_rate_other_pct: num(t.taxOther, 'Other county tax', 0, 5),
			closing_cost_pct: num(t.closing, 'Closing costs', 0, 10) ?? 3
		};
		const list: Offer[] = offers
			.filter((o) => o.lender.trim() || o.rate.trim() || o.s1.trim())
			.map((o, i) => {
				const relative = o.kind === 'relative_buydown';
				const rate = relative ? null : num(o.rate, `Offer ${i + 1} rate`, 0.001, 19.999);
				const steps = relative
					? [o.s1, o.s2, o.s3].map((v, y) => num(v, `Offer ${i + 1} year ${y + 1} points off`, 0, 5)).filter((v): v is number => v !== null)
					: [];
				if (!o.lender.trim()) throw new Error(`Offer ${i + 1}: enter the lender or builder.`);
				if (!relative && rate === null) throw new Error(`Offer ${i + 1}: enter the rate.`);
				if (relative && !steps.some((v) => v > 0)) throw new Error(`Offer ${i + 1}: enter the points off in year 1.`);
				return {
					kind: o.kind,
					steps,
					lender: o.lender.trim(),
					rate_pct: rate,
					apr_pct: num(o.apr, `Offer ${i + 1} APR`, 0.001, 19.999),
					points: num(o.points, `Offer ${i + 1} points`, 0, 5) ?? 0,
					lender_credits: o.credits ?? 0,
					lock_days: whole(o.lockDays, `Offer ${i + 1} lock days`, 0, 365),
					lock_expires: o.lockExpires || null,
					fees: o.fees ?? 0,
					notes: o.notes
				};
			});
		return { profile, offers: list };
	}

	async function save() {
		if (!loaded || loadError) throw new Error('The profile did not load. Nothing was saved.');
		if (view?.access === 'view') throw new Error('This shared mortgage profile is view-only.');
		fill(await api<ProfileView>(profileUrl(), { method: 'PUT', body: body() }));
		clearEstimates();
	}

	function addOffer() {
		offers.push({ kind: 'fixed', s1: '', s2: '', s3: '', lender: '', rate: '', apr: '', points: '0', credits: null, lockDays: '', lockExpires: '', fees: null, notes: '' });
	}

	const income = $derived(monthlyIncome(p.income_amount, p.income_period));
	const dti = $derived(ratio(p.monthly_debts ?? 0, income));
</script>

<svelte:head><title>Mortgage · Scout Guide</title></svelte:head>

<main class="page" data-testid="mortgage-page">
	{#if !loaded}
		<p class="muted">Loading…</p>
	{:else if loadError}
		<p class="error" role="alert">{loadError}</p>
	{:else}
		<div class="mortgage-bar">
			{#if (view?.available_profiles?.length ?? 0) > 1}
				<label class="switcher">
					<span class="muted small">Profile</span>
					<select
						aria-label="Mortgage profile owner"
						value={selectedOwnerId ?? ''}
						onchange={(e) => void loadProfile(Number((e.currentTarget as HTMLSelectElement).value))}
					>
						{#each view?.available_profiles ?? [] as prof (prof.user_id)}
							<option value={prof.user_id}>
								{prof.mine ? `${prof.display_name} (Mine)` : `${prof.display_name} (${prof.access === 'edit' ? 'Can edit' : 'View only'})`}
							</option>
						{/each}
					</select>
				</label>
			{/if}
			{#if view?.access === 'view'}
				<span class="muted small">View-only shared profile</span>
			{/if}
			{#if session.user && view?.mine !== false}
				<ShareButton itemType="mortgage" itemId={session.user.id} title="Share my mortgage profile" />
			{/if}
		</div>

		<section class="card" aria-labelledby="m-rate">
			<h2 id="m-rate">Rate today <InfoTip text="Our estimated rate: the pinned rate, else the median of the public sources below, else the Freddie Mac weekly average adjusted for our credit band, LTV and loan type. An estimate, not an offer." /></h2>
			{#if view?.market}
				<p data-testid="mortgage-market">
					<strong>{pct(view.market.rate_pct)}</strong>
					<span class="muted">· {view.market.label} · {date(view.market.as_of) ?? 'date unknown'}{view.market.stale ? ' (old)' : ''}</span>
				</p>
			{:else}
				<p class="muted" data-testid="mortgage-market">No rate yet</p>
			{/if}
			<RatesTable onchange={refreshMarket} />
		</section>

		<section class="card" aria-labelledby="m-income">
			<h2 id="m-income">Household <InfoTip text="Private by default. Only you and people you share with can view it. The AI sees only computed payments and rates." /></h2>
			<div class="row">
				<div>
					<label for="m-income-amt">Gross income</label>
					<NumberField id="m-income-amt" value={p.income_amount} onchange={(v) => (p.income_amount = v)} />
				</div>
				<div class="narrow">
					<label for="m-income-per">Per</label>
					<select id="m-income-per" bind:value={p.income_period}>
						<option value="annual">Year</option>
						<option value="monthly">Month</option>
					</select>
				</div>
			</div>
			<div class="row">
				<div>
					<label for="m-score1">Credit score 1</label>
					<input id="m-score1" inputmode="numeric" bind:value={t.score1} />
				</div>
				<div>
					<label for="m-score2">Credit score 2</label>
					<input id="m-score2" inputmode="numeric" bind:value={t.score2} />
				</div>
			</div>
			<label for="m-debts">Monthly debts <InfoTip text="Car, card, student and other loan payments each month." /></label>
			<NumberField id="m-debts" value={p.monthly_debts} onchange={(v) => (p.monthly_debts = v)} />
			<p class="calc" data-testid="mortgage-dti">DTI <strong>{dti === null ? '–' : `${dti}%`}</strong> <InfoTip text="Debts over gross monthly income. Each listing shows the front-end and back-end ratios with its payment." /></p>
		</section>

		<section class="card" aria-labelledby="m-down">
			<h2 id="m-down">Cash</h2>
			<div class="row">
				<div>
					<label for="m-cash">Cash to close (all-in) <InfoTip text="All the cash you bring to closing: down payment, closing costs, prepaids and escrow, and points. Each listing gets the down payment that is left." /></label>
					<NumberField id="m-cash" value={p.down_cash} onchange={(v) => (p.down_cash = v)} />
				</div>
				<div class="narrow">
					<label for="m-down-pct">Down % cap <InfoTip text="Optional. The down payment stays at or below this percent of the price. Empty: all the cash that is left." /></label>
					<input id="m-down-pct" inputmode="decimal" bind:value={t.downPct} />
				</div>
			</div>
			<label for="m-reserve">Reserve kept after closing <InfoTip text="Cash you keep in the bank after closing. Not part of the cash to close." /></label>
			<NumberField id="m-reserve" value={p.closing_reserve} onchange={(v) => (p.closing_reserve = v)} />
		</section>

		<section class="card" aria-labelledby="m-loan">
			<h2 id="m-loan">Loan</h2>
			<div class="row">
				<div>
					<label for="m-type">Type</label>
					<select id="m-type" bind:value={p.loan_type}>
						<option value="conventional">Conventional</option>
						<option value="fha">FHA</option>
						<option value="va">VA</option>
					</select>
				</div>
				<div class="narrow">
					<label for="m-term">Term</label>
					<select id="m-term" bind:value={p.term_years}>
						<option value={30}>30 yr</option>
						<option value={15}>15 yr</option>
					</select>
				</div>
			</div>
			<label class="check"><input type="checkbox" bind:checked={p.jumbo_aware} /> Jumbo rate above the conforming limit</label>
			<div class="row">
				<div>
					<label for="m-points">Points <InfoTip text="Discount points you will pay. 1 point is 1 % of the loan." /></label>
					<input id="m-points" inputmode="decimal" bind:value={t.points} />
				</div>
				<div>
					<label for="m-pmi">PMI %/yr <InfoTip text="Empty: a typical rate for the credit band and the LTV." /></label>
					<input id="m-pmi" inputmode="decimal" placeholder="Typical" bind:value={t.pmi} />
				</div>
			</div>
		</section>

		<section class="card" aria-labelledby="m-tax">
			<h2 id="m-tax">Tax and insurance <InfoTip text="Empty fields use county-typical rates in percent of the price each year: Salt Lake 0.56, Utah 0.50, others 0.55. HOA comes from each listing." /></h2>
			<div class="row three">
				<div>
					<label for="m-tax-slco">Salt Lake Co. %</label>
					<input id="m-tax-slco" inputmode="decimal" placeholder="0.56" bind:value={t.taxSlco} />
				</div>
				<div>
					<label for="m-tax-utah">Utah Co. %</label>
					<input id="m-tax-utah" inputmode="decimal" placeholder="0.50" bind:value={t.taxUtah} />
				</div>
				<div>
					<label for="m-tax-other">Other %</label>
					<input id="m-tax-other" inputmode="decimal" placeholder="0.55" bind:value={t.taxOther} />
				</div>
			</div>
			<div class="row">
				<div>
					<label for="m-ins">Insurance $/yr <InfoTip text="Empty: the listing estimate, else 0.35 % of the price." /></label>
					<NumberField id="m-ins" value={p.insurance_annual} onchange={(v) => (p.insurance_annual = v)} placeholder="Listing estimate" />
				</div>
				<div class="narrow">
					<label for="m-closing">Closing %</label>
					<input id="m-closing" inputmode="decimal" bind:value={t.closing} />
				</div>
			</div>
		</section>

		<section class="card" aria-labelledby="m-offers">
			<h2 id="m-offers">Lender offers</h2>
			{#each offers as o, i (i)}
				<fieldset class="offer" data-testid="mortgage-offer">
					<legend>Offer {i + 1}</legend>
					<div class="kind" role="radiogroup" aria-label={`Offer ${i + 1} kind`}>
						<button type="button" role="radio" aria-checked={o.kind === 'fixed'} class:on={o.kind === 'fixed'} onclick={() => (o.kind = 'fixed')}>Fixed rate</button>
						<button type="button" role="radio" aria-checked={o.kind === 'relative_buydown'} class:on={o.kind === 'relative_buydown'} onclick={() => (o.kind = 'relative_buydown')}>Temporary buydown</button>
						<InfoTip text="Temporary buydown: points off the estimated market rate of each listing in the first years, for example 2 in year 1 and 1 in year 2. Then the market rate." />
					</div>
					<div class="row">
						<div>
							<label for={`o-lender-${i}`}>{o.kind === 'fixed' ? 'Lender' : 'Lender or builder'}</label>
							<input id={`o-lender-${i}`} bind:value={o.lender} maxlength="80" />
						</div>
						{#if o.kind === 'fixed'}
							<div class="narrow">
								<label for={`o-rate-${i}`}>Rate %</label>
								<input id={`o-rate-${i}`} inputmode="decimal" bind:value={o.rate} />
							</div>
							<div class="narrow">
								<label for={`o-apr-${i}`}>APR %</label>
								<input id={`o-apr-${i}`} inputmode="decimal" bind:value={o.apr} />
							</div>
						{/if}
					</div>
					{#if o.kind === 'relative_buydown'}
						<div class="row three">
							<div>
								<label for={`o-s1-${i}`}>Year 1 points off</label>
								<input id={`o-s1-${i}`} inputmode="decimal" placeholder="2" bind:value={o.s1} />
							</div>
							<div>
								<label for={`o-s2-${i}`}>Year 2 points off</label>
								<input id={`o-s2-${i}`} inputmode="decimal" placeholder="1" bind:value={o.s2} />
							</div>
							<div>
								<label for={`o-s3-${i}`}>Year 3 points off</label>
								<input id={`o-s3-${i}`} inputmode="decimal" placeholder="0" bind:value={o.s3} />
							</div>
						</div>
					{/if}
					<div class="row">
						<div class="narrow">
							<label for={`o-points-${i}`}>Points</label>
							<input id={`o-points-${i}`} inputmode="decimal" bind:value={o.points} />
						</div>
						<div>
							<label for={`o-credits-${i}`}>Lender credits $</label>
							<NumberField id={`o-credits-${i}`} value={o.credits} onchange={(v) => (o.credits = v)} />
						</div>
						<div>
							<label for={`o-fees-${i}`}>Fees $</label>
							<NumberField id={`o-fees-${i}`} value={o.fees} onchange={(v) => (o.fees = v)} />
						</div>
					</div>
					<div class="row">
						<div class="narrow">
							<label for={`o-lock-${i}`}>Lock days</label>
							<input id={`o-lock-${i}`} inputmode="numeric" bind:value={o.lockDays} />
						</div>
						<div>
							<label for={`o-exp-${i}`}>Lock expires</label>
							<input id={`o-exp-${i}`} type="date" bind:value={o.lockExpires} />
						</div>
					</div>
					<label for={`o-notes-${i}`}>Notes</label>
					<textarea id={`o-notes-${i}`} rows="2" maxlength="2000" bind:value={o.notes}></textarea>
					<button type="button" class="remove" onclick={() => offers.splice(i, 1)}>Remove</button>
				</fieldset>
			{/each}
			<button type="button" onclick={addOffer} data-testid="mortgage-add-offer">Add offer</button>
		</section>
	{/if}
</main>

<style>
	.mortgage-bar {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		justify-content: space-between;
		gap: 8px;
		margin-bottom: 12px;
	}
	.switcher {
		display: inline-flex;
		align-items: center;
		gap: 8px;
		margin: 0;
	}
	.row {
		display: flex;
		gap: 8px;
	}
	.row > div {
		flex: 1;
		min-width: 0;
	}
	.row > .narrow {
		flex: 0 0 96px;
	}
	.check {
		display: flex;
		align-items: center;
		gap: 8px;
	}
	.check input {
		width: auto;
		min-height: 0;
	}
	.calc {
		margin: 10px 0 0;
	}
	.kind {
		display: flex;
		align-items: center;
		gap: 4px;
		margin: 4px 0;
	}
	.kind button {
		padding: 0 10px;
		font-size: 0.9rem;
	}
	.kind button.on {
		border-color: var(--accent);
		color: var(--accent);
		font-weight: 600;
	}
	.offer {
		border: 1px solid var(--border);
		border-radius: var(--radius);
		margin: 0 0 12px;
		padding: 4px 12px 12px;
	}
	textarea {
		width: 100%;
		box-sizing: border-box;
		border: 1px solid var(--border);
		border-radius: var(--radius);
		background: var(--surface);
		padding: 8px 12px;
	}
	.remove {
		margin-top: 8px;
		color: var(--danger);
	}
	h2 {
		font-size: 1.05rem;
	}
</style>
