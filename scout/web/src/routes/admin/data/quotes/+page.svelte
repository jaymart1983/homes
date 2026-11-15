<!--
	Insurance quotes (work package PC-8, subsystem-property-context.md sections 6.4 and 6.5).
	A person enters the result of a real quote. The app then calculates the calibration of each area.
	The page stores no personal data. Each value shows as Svelte text. The page sends no request to another host.
	A link /admin/data/quotes?listing=<id> opens the form for one listing.
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { page } from '$app/state';
	import { api, errorText } from '../../../../lib/api';

	type Line = 'ho3' | 'flood' | 'earthquake';

	interface Quote {
		id: number;
		listing_id: number;
		carrier: string;
		quoted_on: string;
		line: Line;
		dwelling_limit: number | null;
		deductible: number | null;
		liability_limit: number | null;
		premium: string | number;
		note: string | null;
		hidden: boolean;
		address_line: string | null;
		city: string | null;
		state: string | null;
		used: boolean;
		skip_reason: string | null;
		ratio: number | null;
	}

	interface Area {
		name: string;
		status: string;
		state: string;
		quotes: number;
		k_area: number | null;
		rule: number | null;
		primary: string | null;
		low_confidence: boolean | null;
		median_model_error: number | null;
		median_redfin_error: number | null;
		redfin_quotes: number;
		redfin_wins: number;
	}

	interface State {
		quotes: Quote[];
		calibration: { areas: Record<string, Area> };
		stale: boolean;
		areas: { county_fips: string; name: string }[];
		min_quotes: number;
	}

	/** The answer to a save when the quote is stored but the calculation failed. */
	interface SavedOnly {
		id: number;
		calibration_error: string;
	}

	interface Draft {
		listing_id: string;
		carrier: string;
		quoted_on: string;
		line: Line;
		dwelling_limit: string;
		deductible: string;
		liability_limit: string;
		premium: string;
		note: string;
	}

	const LINES: Record<Line, string> = { ho3: 'HO-3', flood: 'Flood', earthquake: 'Earthquake' };
	const SKIP: Record<string, string> = {
		hidden: 'Hidden',
		not_ho3: 'Not HO-3',
		county_not_known: 'No area',
		no_model_value: 'No model value'
	};
	const SKIP_HELP: Record<string, string> = {
		hidden: 'The calibration ignores a hidden quote.',
		not_ho3: 'Only HO-3 quotes calibrate the model.',
		county_not_known: 'The listing is not in Salt Lake County, Lehi or Ada County.',
		no_model_value: 'The model has no HO-3 value for this listing. The listing needs square feet or a price.'
	};
	const PRIMARY: Record<string, string> = { model: 'Model', redfin: 'Redfin', quotes: 'Quotes only' };
	const RULE_HELP: Record<number, string> = {
		1: 'Rule 1: both median errors are more than 35 %. The panel shows the real quotes and the fallback values.',
		2: 'Rule 2: the Redfin error is lower for most quotes. The model range is the second value.',
		3: 'Rule 3: the median model error is 35 % or less.',
		4: 'Rule 4: the median model error is more than 35 %. The model range has the label "low confidence".'
	};
	const HELP =
		'Enter the result of a real quote from an agent. Do not enter personal data. ' +
		'An area needs 3 HO-3 quotes. The factor is the median of (premium / dwelling limit) / (model middle value / model coverage). ' +
		'The daily estimate job applies a new factor.';

	let data = $state<State | null>(null);
	let error = $state('');
	let saved = $state('');
	let busy = $state(false);
	let adding = $state(false);
	let draft = $state<Draft>(blank(''));
	let label = $state('');

	function today(): string {
		const d = new Date();
		const two = (n: number) => String(n).padStart(2, '0');
		return `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}`;
	}

	function blank(listing: string): Draft {
		return {
			listing_id: listing,
			carrier: '',
			quoted_on: today(),
			line: 'ho3',
			dwelling_limit: '',
			deductible: '1000',
			liability_limit: '300000',
			premium: '',
			note: ''
		};
	}

	function int(text: string): number | null {
		const clean = String(text).replace(/[,\s$]/g, '');
		return /^[0-9]+$/.test(clean) ? Number(clean) : null;
	}

	function usd(value: string | number | null): string {
		if (value === null || value === '') return '–';
		const n = Number(value);
		return Number.isFinite(n) ? n.toLocaleString('en-US', { maximumFractionDigits: 2 }) : '–';
	}

	function pct(value: number | null): string {
		return value === null ? '–' : `${Math.round(value * 100)} %`;
	}

	function place(q: Quote): string {
		return [q.address_line, q.city, q.state].filter(Boolean).join(', ') || `Listing ${q.listing_id}`;
	}

	function areaHelp(a: Area): string {
		const parts = [];
		if (a.rule) parts.push(RULE_HELP[a.rule] ?? '');
		if (a.state === 'k_out_of_range') parts.push('The factor is outside 0.1 to 10. Examine the quotes.');
		if (a.median_model_error !== null) parts.push(`Median model error: ${pct(a.median_model_error)}.`);
		if (a.median_redfin_error !== null) {
			parts.push(`Median Redfin error: ${pct(a.median_redfin_error)} (${a.redfin_quotes} quotes).`);
		}
		return parts.join(' ');
	}

	function primaryText(a: Area): string {
		if (!a.primary) return a.state === 'k_out_of_range' ? 'Factor out of range' : '–';
		return PRIMARY[a.primary] + (a.low_confidence ? ' · low confidence' : '');
	}

	async function load() {
		try {
			data = await api<State>('/api/explorer/insurance-quotes');
		} catch (err) {
			error = errorText(err);
		}
	}

	async function lookup() {
		label = '';
		const id = int(draft.listing_id);
		if (id === null || id < 1) return;
		try {
			const l = await api<{ address_line: string | null; city: string | null; state: string | null }>(
				`/api/explorer/insurance-quotes/listing/${id}`
			);
			label = [l.address_line, l.city, l.state].filter(Boolean).join(', ');
		} catch (err) {
			label = errorText(err);
		}
	}

	function open(listing: string) {
		error = '';
		saved = '';
		draft = blank(listing);
		adding = true;
		void lookup();
	}

	async function run(path: string, body: unknown, done: string) {
		busy = true;
		error = '';
		saved = '';
		try {
			const next = await api<State | SavedOnly>(path, { method: 'POST', body });
			adding = false;
			if ('calibration_error' in next) {
				// The quote is stored. Close the form, so a second save cannot store it again.
				saved = 'Saved. Calculation failed.';
				await load();
			} else {
				data = next;
				saved = done;
			}
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function save() {
		const body = {
			listing_id: int(draft.listing_id),
			carrier: draft.carrier.trim(),
			quoted_on: draft.quoted_on,
			line: draft.line,
			dwelling_limit: int(draft.dwelling_limit),
			deductible: int(draft.deductible),
			liability_limit: int(draft.liability_limit),
			premium: draft.premium.replace(/[,\s$]/g, ''),
			note: draft.note.trim() || null
		};
		if (body.listing_id === null) {
			error = 'Enter a listing ID.';
			return;
		}
		await run('/api/explorer/insurance-quotes', body, 'Saved.');
	}

	onMount(async () => {
		await load();
		const listing = page.url.searchParams.get('listing') ?? '';
		if (/^[0-9]{1,18}$/.test(listing)) open(listing);
	});
</script>

<svelte:head><title>Quotes · Scout Guide</title></svelte:head>

<main class="page">
	<h1>Insurance quotes <span class="info" title={HELP} aria-label={HELP} role="img">ⓘ</span></h1>

	{#if error}<p class="error" role="alert">{error}</p>{/if}
	{#if saved}<p class="muted" role="status">{saved}</p>{/if}

	{#if data}
		<div class="card">
			<div class="head">
				<h2>Calibration</h2>
				<div class="buttons">
					{#if data.stale}
						<span class="tag warn" title="A quote or a model input changed after the last calculation.">Stale</span>
					{/if}
					<button disabled={busy} onclick={() => run('/api/explorer/insurance-quotes/recalculate', undefined, 'Calculated.')}
						>Recalculate</button
					>
				</div>
			</div>
			<div class="scroll">
				<table data-testid="calibration">
					<thead>
						<tr>
							<th>Area</th>
							<th title={`HO-3 quotes that count. An area needs ${data.min_quotes}.`}>Quotes</th>
							<th title="k_area. The model multiplies low, middle and high by this factor.">Factor</th>
							<th>Status</th>
							<th title="The value that the listing panel shows first (design section 6.5).">Primary value</th>
						</tr>
					</thead>
					<tbody>
						{#each data.areas as ref (ref.county_fips)}
							{@const a = data.calibration.areas[ref.county_fips]}
							<tr>
								<td>{ref.name}</td>
								<td>{a?.quotes ?? 0}</td>
								<td>{a?.k_area ?? '–'}</td>
								<td>{a?.status ?? 'Not calibrated'}</td>
								<td title={a ? areaHelp(a) : ''}>{a ? primaryText(a) : '–'}</td>
							</tr>
						{/each}
					</tbody>
				</table>
			</div>
		</div>

		{#if !adding}
			<button class="primary" onclick={() => open('')}>Add quote</button>
		{:else}
			<form class="card" onsubmit={(e) => (e.preventDefault(), save())}>
				<h2>New quote</h2>
				<label for="q-listing" title="The number in the listing link /l/<ID>.">Listing ID</label>
				<input id="q-listing" required inputmode="numeric" maxlength="18" bind:value={draft.listing_id} onblur={lookup} />
				{#if label}<span class="muted small">{label}</span>{/if}
				<label for="q-line">Line</label>
				<select id="q-line" bind:value={draft.line}>
					{#each Object.entries(LINES) as [key, text] (key)}<option value={key}>{text}</option>{/each}
				</select>
				<label for="q-carrier">Carrier</label>
				<input id="q-carrier" required maxlength="120" bind:value={draft.carrier} />
				<label for="q-date">Date</label>
				<input id="q-date" type="date" required bind:value={draft.quoted_on} />
				<label for="q-limit" title="The dwelling coverage that the agent used. An HO-3 quote needs it.">Dwelling limit (USD)</label>
				<input id="q-limit" inputmode="numeric" maxlength="12" required={draft.line === 'ho3'} bind:value={draft.dwelling_limit} />
				<label for="q-ded" title="Ask for 1,000 USD.">Deductible (USD)</label>
				<input id="q-ded" inputmode="numeric" maxlength="12" bind:value={draft.deductible} />
				<label for="q-liab" title="Ask for 300,000 USD.">Liability limit (USD)</label>
				<input id="q-liab" inputmode="numeric" maxlength="12" bind:value={draft.liability_limit} />
				<label for="q-premium">Premium (USD each year)</label>
				<input id="q-premium" required inputmode="decimal" maxlength="12" bind:value={draft.premium} />
				<label for="q-note" title="No personal data.">Note</label>
				<input id="q-note" maxlength="1000" bind:value={draft.note} />
				<div class="buttons">
					<button type="submit" class="primary" disabled={busy}>Save</button>
					<button type="button" onclick={() => (adding = false)}>Cancel</button>
				</div>
			</form>
		{/if}

		<h2>Quotes</h2>
		{#if data.quotes.length === 0}
			<p class="muted">No quote.</p>
		{:else}
			<div class="scroll">
				<table data-testid="quotes">
					<thead>
						<tr>
							<th>Date</th>
							<th>Listing</th>
							<th>Carrier</th>
							<th>Line</th>
							<th>Limit</th>
							<th>Premium</th>
							<th title="(premium / dwelling limit) / (model middle value / model coverage)">Ratio</th>
							<th>Use</th>
							<th></th>
						</tr>
					</thead>
					<tbody>
						{#each data.quotes as q (q.id)}
							<tr class:off={q.hidden}>
								<td>{q.quoted_on}</td>
								<td title={q.note ?? ''}>{place(q)} <span class="muted">#{q.listing_id}</span></td>
								<td>{q.carrier}</td>
								<td>{LINES[q.line]}</td>
								<td>{usd(q.dwelling_limit)}</td>
								<td>{usd(q.premium)}</td>
								<td>{q.ratio ?? '–'}</td>
								<td title={q.skip_reason ? (SKIP_HELP[q.skip_reason] ?? '') : ''}
									>{q.used ? 'Used' : (SKIP[q.skip_reason ?? ''] ?? '–')}</td
								>
								<td>
									<button
										disabled={busy}
										onclick={() =>
											run(`/api/explorer/insurance-quotes/${q.id}/${q.hidden ? 'unhide' : 'hide'}`, undefined, q.hidden ? 'Shown.' : 'Hidden.')}
										>{q.hidden ? 'Show' : 'Hide'}</button
									>
								</td>
							</tr>
						{/each}
					</tbody>
				</table>
			</div>
		{/if}
	{:else if !error}
		<p class="muted">Loading…</p>
	{/if}
</main>

<style>
	.head {
		display: flex;
		justify-content: space-between;
		align-items: center;
		gap: 8px;
		flex-wrap: wrap;
	}
	.head h2 {
		margin: 0;
	}
	.buttons {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 8px;
		margin-top: 12px;
	}
	.head .buttons {
		margin-top: 0;
	}
	.info {
		font-size: 0.9rem;
		color: var(--text-2);
		cursor: help;
	}
	.scroll {
		overflow-x: auto;
	}
	table {
		border-collapse: collapse;
		width: 100%;
		font-size: 0.9rem;
	}
	th,
	td {
		text-align: left;
		padding: 6px 10px 6px 0;
		border-bottom: 1px solid var(--border);
		white-space: nowrap;
	}
	th[title],
	td[title]:not([title='']),
	label[title] {
		text-decoration: underline dotted;
		cursor: help;
	}
	tr.off td {
		color: var(--text-2);
	}
	.tag {
		background: var(--surface-2);
		border-radius: 999px;
		padding: 0 10px;
		font-size: 0.85rem;
	}
	.small {
		font-size: 0.85rem;
	}
</style>
