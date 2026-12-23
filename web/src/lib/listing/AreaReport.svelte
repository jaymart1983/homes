<!--
	Area report section of the listing panel (work package AI-8b, subsystem-area-intel.md sections 3.1 to 3.3).
	- The button asks the app for a report. The worker gets the data. This page sends no outside request.
	- The section shows the stored report: house permits, three distance bands, plans, parcel data, links
	  and the source list. A failed source is always visible.
	- The map draws the parcel polygon and the report items of the open listing (lib/map/layers/areaReport.ts).
	- Each link opens only on a tap, in a new tab, with no referrer. A listing portal URL stays plain text.
	- Each text comes from the API as plain text. No value reaches the page as HTML.
	- The page text is short. Each explanation is in a tooltip or behind an info button.
-->
<script lang="ts">
	import { onDestroy } from 'svelte';
	import { errorText } from '../api';
	import { date, price } from '../format';
	import { clearAreaReport, showAreaReport } from '../map/areaReportOverlay.svelte';
	import { linkHost, safeExternal } from '../place/links';
	import {
		attributeText,
		bands,
		DEFAULT_CHOICE,
		EMPTY_PERMIT_TEXT,
		futureLandUse,
		housePermits,
		isFailed,
		isFinished,
		isOpen,
		kindText,
		linkText,
		loadDetail,
		loadFeatures,
		loadReport,
		miles,
		outcomeText,
		outcomeTip,
		partsOf,
		percent,
		planGroups,
		POLL_MAX,
		POLL_MS,
		RADIUS_CHOICES,
		requestReport,
		sameChoice,
		statusLine,
		type Choice,
		type CityLink,
		type Detail,
		type Item,
		type ReportView
	} from './areaReport';

	let { listingId }: { listingId: number } = $props();

	let view = $state<ReportView | null>(null);
	let detail = $state<Detail | null>(null);
	let error = $state('');
	let busy = $state(false);
	let choice = $state<Choice>({ ...DEFAULT_CHOICE });
	let showPermitInfo = $state(false);
	let copied = $state(false);

	let ctrl = new AbortController();
	let timer: ReturnType<typeof setTimeout> | null = null;
	let polls = 0;
	let shownReport: number | null = null;
	// The report of the last request, when the server answered with a finished report and created no row.
	// A fresh older report can cover a request. The newest finished report is then a different one.
	let pinned: number | null = null;

	const stored = $derived(view?.stored ?? null);
	const current = $derived(view?.current ?? null);
	const refreshAt = $derived(view?.limits.refresh_available_at ?? null);
	const isRefresh = $derived(sameChoice(stored, choice));
	const refreshWait = $derived(isRefresh && !!refreshAt && Date.parse(refreshAt) > Date.now());
	const noneLeft = $derived(!!view && view.limits.remaining_today <= 0);
	const canRequest = $derived(!!view && !busy && !isOpen(current) && partsOf(choice).length > 0 && !refreshWait && !noneLeft);
	const buttonTip = $derived(
		refreshWait
			? `One refresh in 24 hours for each listing. Next refresh: ${when(refreshAt)}.`
			: noneLeft
				? `The daily limit of ${view?.limits.daily_limit} reports is reached.`
				: view
					? `${view.limits.remaining_today} of ${view.limits.daily_limit} reports left today.`
					: ''
	);

	function when(v: string | null): string {
		if (!v) return '';
		const d = new Date(v);
		return Number.isNaN(d.getTime()) ? v : d.toLocaleString('en-US', { dateStyle: 'medium', timeStyle: 'short' });
	}

	async function load(): Promise<void> {
		const signal = ctrl.signal;
		try {
			const v = await loadReport(listingId, signal, pinned);
			if (signal.aborted) return;
			view = v;
			error = '';
			void loadParts(v);
			schedule(v);
		} catch (err) {
			if (!signal.aborted) error = errorText(err);
		}
	}

	/** Load the detail data and the map features one time for each stored report. */
	async function loadParts(v: ReportView): Promise<void> {
		const id = v.stored?.report_id ?? null;
		if (id === shownReport) return;
		shownReport = id;
		if (id === null) {
			detail = null;
			clearAreaReport();
			return;
		}
		const signal = ctrl.signal;
		const [d, f] = await Promise.allSettled([loadDetail(listingId, id, signal), loadFeatures(listingId, id, signal)]);
		if (signal.aborted || shownReport !== id) return;
		detail = d.status === 'fulfilled' ? d.value : null;
		// A failed feature request leaves the map with no report layer. The text of the report stays.
		showAreaReport(f.status === 'fulfilled' ? f.value : null);
	}

	/** Ask again while the report is in the queue or runs. A report for tomorrow needs no poll. */
	function schedule(v: ReportView): void {
		if (timer) clearTimeout(timer);
		timer = null;
		const state = v.current?.state;
		if ((state === 'queued' || state === 'running') && polls < POLL_MAX) {
			polls++;
			timer = setTimeout(load, POLL_MS);
		}
	}

	async function request(): Promise<void> {
		if (!canRequest) return;
		busy = true;
		error = '';
		try {
			const answer = await requestReport(listingId, partsOf(choice), choice.radius, isRefresh);
			// A new report replaces the shown report when it is finished. A cover report shows now.
			pinned = !answer.created && isFinished(answer.report) ? answer.report.report_id : null;
			polls = 0;
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
		const keep = error;
		await load();
		if (keep) error = keep;
	}

	let section = $state<HTMLElement | null>(null);

	/** The report button of the panel action bar: show this section and ask for a report when allowed. */
	export function ask(): void {
		section?.scrollIntoView({ block: 'start', behavior: 'smooth' });
		void request();
	}

	async function copyApn(apn: string): Promise<void> {
		try {
			await navigator.clipboard.writeText(apn);
			copied = true;
			setTimeout(() => (copied = false), 2000);
		} catch {
			// The parcel number stays on the page as text. The person can select it.
		}
	}

	function permitLinks(links: CityLink[] | undefined): { label: string; url: string }[] {
		const out: { label: string; url: string }[] = [];
		for (const l of links ?? []) {
			const url = safeExternal(l.search_url) ?? safeExternal(l.url);
			if (url) out.push({ label: linkText(l), url });
		}
		return out;
	}

	function itemTitle(i: Item): string {
		return i.title || i.permit_number || kindText(i.kind) || 'Item';
	}

	function itemFacts(i: Item): string {
		const span = i.starts_on && i.ends_on ? `${date(i.starts_on)} to ${date(i.ends_on)}` : i.starts_on ? date(i.starts_on) : i.ends_on ? `to ${date(i.ends_on)}` : null;
		return [
			kindText(i.kind),
			i.item_type === 'permit' && i.title ? i.permit_number : null,
			i.status,
			i.agency,
			i.plan_name,
			i.start_year ? `Start ${i.start_year}` : null,
			span,
			i.hearing_on ? `Hearing ${date(i.hearing_on)}` : null,
			i.full_closure ? 'Full closure' : null,
			typeof i.value_usd === 'number' ? price(i.value_usd) : null,
			i.relation === 'on_parcel' ? null : miles(i.distance_m)
		]
			.filter(Boolean)
			.join(' · ');
	}

	$effect(() => {
		// A new listing gets a new component (the panel has a key). This effect runs one time.
		void load();
	});

	onDestroy(() => {
		ctrl.abort();
		if (timer) clearTimeout(timer);
		clearAreaReport();
	});
</script>

{#snippet outside(url: string, label: string)}
	<!-- An outside link on a tap only. resolve() is for app routes, not for an outside host. -->
	<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
	<a href={url}
		target="_blank"
		rel="noopener noreferrer"
		referrerpolicy="no-referrer"
		title={linkHost(url)}
		data-sveltekit-preload-data="off"
		data-sveltekit-preload-code="off"
		data-sveltekit-reload>{label}</a
	>
{/snippet}

{#snippet stale(note: string | null | undefined)}
	<span class="tag warn" title={note || 'The source is not current. A record can be missing.'}>Stale source</span>
{/snippet}

{#snippet row(i: Item)}
	{@const url = safeExternal(i.link_url)}
	<li data-testid="report-item">
		<span class="dot {i.item_type}"></span>
		<div>
			<div class="title">
				{itemTitle(i)}
				{#if i.source_stale}{@render stale(null)}{/if}
			</div>
			{#if i.description && i.description !== i.title}<div class="small">{i.description}</div>{/if}
			<div class="muted small">
				{itemFacts(i)}
				{#if url}· {@render outside(url, 'Source page')}{/if}
			</div>
		</div>
	</li>
{/snippet}

<section class="report" data-testid="area-report" bind:this={section}>
	<h3>Area report</h3>
	<p class="status" data-testid="area-report-status" aria-live="polite">{statusLine(current)}</p>

	<div class="choices">
		<label title="Building permits on the parcel of this house."><input type="checkbox" bind:checked={choice.permits} /> Permits on this house</label>
		<label title="Permits, road work, development applications and plans inside the radius."><input type="checkbox" bind:checked={choice.activity} /> Activity nearby</label>
		<label title="Parcel data from the county and city GIS."><input type="checkbox" bind:checked={choice.parcel} /> Parcel data (official GIS)</label>
	</div>
	<div class="ask">
		<label class="radius">
			<span>Radius</span>
			<select bind:value={choice.radius} aria-label="Radius">
				{#each RADIUS_CHOICES as r (r)}<option value={r}>{r} mi</option>{/each}
			</select>
		</label>
		<button class="primary" onclick={request} disabled={!canRequest} title={buttonTip} data-testid="area-report-button">
			{isRefresh ? 'Refresh' : 'Get area report'}
		</button>
	</div>
	{#if error}<p class="error small" role="alert">{error}</p>{/if}

	{#if stored}
		{@const r = stored}
		{@const hp = r.summary?.house_permit}
		{@const onHouse = housePermits(r)}
		{@const plans = planGroups(r)}
		{@const flu = futureLandUse(r)}
		{#if current && current.report_id !== r.report_id}
			<p class="muted small">Stored report: {when(r.finished_at)}</p>
		{/if}

		{#if r.parts.includes('house_permit')}
			<h4>
				Permits on this house
				{#if hp?.stale}{@render stale(null)}{/if}
			</h4>
			{#if onHouse.length}
				<ul class="items" data-testid="house-permits">
					{#each onHouse as i (`${i.item_type}:${i.item_id}`)}{@render row(i)}{/each}
				</ul>
			{/if}
			{#if hp?.text || hp?.status === 'empty'}
				<p class="small empty" data-testid="permit-empty">
					No record in this source
					<button class="info" aria-label="About this result" aria-expanded={showPermitInfo} title={hp?.text || EMPTY_PERMIT_TEXT} onclick={() => (showPermitInfo = !showPermitInfo)}>i</button>
				</p>
				{#if showPermitInfo}<p class="note small" role="note" data-testid="permit-empty-text">{hp?.text || EMPTY_PERMIT_TEXT}</p>{/if}
			{:else if hp?.status === 'no_layer'}
				<p class="small empty" title="This city has no machine source for permits. Use the city permit search.">No source for this city</p>
			{:else if hp?.status === 'not_checked'}
				<p class="small empty" title="Each permit source failed, or the parcel is not known.">Not checked</p>
			{/if}
			<p class="links small" data-testid="permit-links">
				{#each permitLinks(hp?.links) as l (l.url)}{@render outside(l.url, l.label)}{/each}
				{#if hp?.apn}
					<span class="mono" data-testid="permit-apn">{hp.apn}</span>
					<button class="mini" onclick={() => copyApn(hp.apn ?? '')} title="Copy the parcel number.">{copied ? 'Copied' : 'Copy'}</button>
				{/if}
			</p>
		{/if}

		{#if r.parts.includes('activity')}
			<h4>Nearby</h4>
			{#each bands(r) as b (b.key)}
				<div class="band" data-testid="band">
					<h5>{b.label} <span class="muted">({b.items.length})</span></h5>
					{#if b.items.length}
						<ul class="items">
							{#each b.items as i (`${i.item_type}:${i.item_id}`)}{@render row(i)}{/each}
						</ul>
					{/if}
				</div>
			{/each}
			{#if r.item_total > r.items.length}<p class="muted small">{r.items.length} of {r.item_total} items</p>{/if}
		{/if}

		{#if r.parts.includes('plan')}
			<h4>Plans</h4>
			{#each flu as i (`${i.item_type}:${i.item_id}`)}
				{@const url = safeExternal(i.link_url)}
				<p class="small" data-testid="future-land-use">
					Future land use: {i.land_use || i.title}
					{#if i.source_stale}{@render stale(null)}{/if}
					{#if url}· {@render outside(url, 'General plan')}{/if}
				</p>
			{/each}
			{#if plans.near.length}
				<ul class="items" data-testid="plans">
					{#each plans.near as i (`${i.item_type}:${i.item_id}`)}{@render row(i)}{/each}
				</ul>
			{:else if !flu.length && !plans.longRange.length}
				<p class="muted small">None</p>
			{/if}
			{#if plans.longRange.length}
				<details data-testid="long-range">
					<summary>Long-range (after {plans.lastYear}) ({plans.longRange.length})</summary>
					<ul class="items">
						{#each plans.longRange as i (`${i.item_type}:${i.item_id}`)}{@render row(i)}{/each}
					</ul>
				</details>
			{/if}
		{/if}

		{#if detail?.parcel}
			{@const p = detail.parcel}
			{@const zoningUrl = safeExternal(p.zoning_code_url)}
			<h4>Parcel</h4>
			<dl class="facts" data-testid="parcel">
				<dt>Parcel</dt><dd class="mono">{p.apn}</dd>
				{#if p.acres !== null}<dt>Acres</dt><dd>{p.acres}</dd>{/if}
				{#if p.land_use_code}<dt>Land use</dt><dd>{p.land_use_code}</dd>{/if}
				{#if p.market_value !== null}<dt>Market value</dt><dd>{price(p.market_value)}{p.tax_year ? ` (${p.tax_year})` : ''}</dd>{/if}
				{#if p.land_value !== null}<dt>Land</dt><dd>{price(p.land_value)}</dd>{/if}
				{#if p.building_value !== null}<dt>Building</dt><dd>{price(p.building_value)}</dd>{/if}
				{#if p.taxable_value !== null}<dt>Taxable value</dt><dd>{price(p.taxable_value)}</dd>{/if}
				{#if p.tax_rate !== null}<dt>Tax rate</dt><dd>{percent(p.tax_rate)}{p.tax_district ? ` (district ${p.tax_district})` : ''}</dd>{/if}
				{#if p.year_built}<dt>Year built</dt><dd>{p.year_built}</dd>{/if}
				{#if p.building_sqft !== null}<dt>Building area</dt><dd>{p.building_sqft.toLocaleString('en-US')} sq ft</dd>{/if}
				{#if p.zoning || p.zoning_class}
					<dt>Zoning</dt>
					<dd>
						{[p.zoning, p.zoning_class].filter(Boolean).join(' · ')}
						{#if zoningUrl}· {@render outside(zoningUrl, 'Code')}{/if}
					</dd>
				{/if}
				{#if p.future_land_use}<dt>Future land use</dt><dd>{p.future_land_use}</dd>{/if}
				{#if p.subdivision}<dt>Subdivision</dt><dd>{p.subdivision}</dd>{/if}
				{#if p.lot}<dt>Lot</dt><dd>{p.lot}</dd>{/if}
				{#if p.block}<dt>Block</dt><dd>{p.block}</dd>{/if}
				{#if p.legal_desc}<dt>Legal</dt><dd class="small">{p.legal_desc}</dd>{/if}
				{#if p.last_vesting_entry}<dt>Vesting entry</dt><dd class="mono">{p.last_vesting_entry}</dd>{/if}
			</dl>
			{#if detail.districts.length}
				<details data-testid="tax-entities">
					<summary title="Information only. The rates are not added.">Taxing entities ({detail.districts.length})</summary>
					<ul class="plain small">
						{#each detail.districts as d (`${d.layer_key}:${d.name}`)}
							<li>{d.name}{d.rate_info !== null ? ` · ${percent(d.rate_info)}` : ''}</li>
						{/each}
					</ul>
				</details>
			{/if}
			{#if detail.documents.length}
				<details data-testid="parcel-documents">
					<summary>Recorded documents ({detail.documents.length})</summary>
					<ul class="plain small">
						{#each detail.documents as d (d.doc_ref)}
							{@const url = safeExternal(d.link_url)}
							<li>
								<span class="mono">{d.doc_ref}</span>
								{[d.doc_type, date(d.recorded_on)].filter(Boolean).join(' · ')}
								{#if url}· {@render outside(url, 'Open')}{/if}
							</li>
						{/each}
					</ul>
				</details>
			{/if}
		{:else if r.parts.includes('parcel') && detail}
			<h4>Parcel</h4>
			<p class="muted small" title="No parcel of the official GIS matched this listing.">No parcel</p>
		{/if}
		{#if detail?.attributes.length}
			<details class="drawer" data-testid="official-attributes">
				<summary>All official attributes</summary>
				{#each detail.attributes as a (a.layer_key)}
					<h5 title={a.attribution ?? ''}>{a.source} <span class="muted mono">{a.layer_key}</span></h5>
					<p class="muted small">{when(a.seen_at)}</p>
					{#each a.rows as attrs, n (n)}
						<dl class="attrs" data-testid="attribute-row">
							{#each Object.entries(attrs) as [k, v] (k)}
								<dt class="mono">{k}</dt><dd>{attributeText(v)}</dd>
							{/each}
						</dl>
					{/each}
				{/each}
			</details>
		{/if}

		{#if detail?.links.length}
			<h4>Links</h4>
			<p class="links small" data-testid="report-links">
				{#each detail.links as l (`${l.area}:${l.kind}`)}
					{@const url = safeExternal(l.kind === 'permit_portal' ? (l.search_url ?? l.url) : l.url)}
					{#if url}
						{@render outside(url, linkText(l))}
					{:else}
						<span class="mono">{l.url}</span>
					{/if}
				{/each}
			</p>
		{/if}

		<details data-testid="report-sources" open={r.sources.some(isFailed)}>
			<summary>Sources ({r.sources.length})</summary>
			<ul class="plain small">
				{#each r.sources as s (s.layer_key)}
					<li data-testid="report-source" data-outcome={s.outcome}>
						<span class="mono">{s.layer_key}</span>
						<span class="tag" class:bad={isFailed(s)} title={outcomeTip(s)}>{outcomeText(s)}</span>
						{#if s.stale}{@render stale(s.state_note)}{/if}
					</li>
				{/each}
			</ul>
		</details>
	{/if}
</section>

<style>
	.report {
		margin-top: 16px;
		font-size: 0.9rem;
	}
	h3 {
		font-size: 1rem;
		margin: 16px 0 6px;
	}
	h4 {
		font-size: 0.95rem;
		margin: 14px 0 4px;
	}
	h5 {
		font-size: 0.85rem;
		margin: 8px 0 2px;
	}
	.status {
		margin: 0 0 8px;
		font-weight: 600;
	}
	.choices {
		display: grid;
		gap: 2px;
	}
	.choices label {
		display: flex;
		align-items: center;
		gap: 8px;
		min-height: 36px;
	}
	.choices input {
		width: 20px;
		min-height: 20px;
		height: 20px;
		padding: 0;
		flex: none;
	}
	.ask {
		display: flex;
		align-items: flex-end;
		gap: 8px;
		margin: 6px 0;
	}
	.radius {
		display: grid;
		gap: 2px;
		font-size: 0.8rem;
		color: var(--text-2);
		width: 110px;
	}
	.small {
		font-size: 0.82rem;
	}
	.items,
	.plain {
		list-style: none;
		padding: 0;
		margin: 0;
	}
	.items li {
		display: flex;
		gap: 8px;
		padding: 4px 0;
		border-top: 1px solid var(--border);
	}
	.plain li {
		padding: 3px 0;
		display: flex;
		flex-wrap: wrap;
		gap: 6px;
		align-items: center;
	}
	.title {
		font-weight: 600;
		overflow-wrap: anywhere;
	}
	.dot {
		width: 10px;
		height: 10px;
		border-radius: 50%;
		flex: none;
		margin-top: 5px;
		background: var(--report-activity, #d97706);
	}
	.dot.permit {
		background: var(--report-permit, #0369a1);
	}
	.dot.plan {
		background: var(--report-plan, #7c3aed);
	}
	.tag {
		display: inline-block;
		padding: 0 6px;
		border-radius: 6px;
		border: 1px solid var(--border);
		font-size: 0.75rem;
		font-weight: 400;
		white-space: nowrap;
	}
	.tag.warn {
		background: var(--warn-bg);
		color: var(--warn-text);
		border-color: transparent;
	}
	.tag.bad {
		color: var(--danger);
		border-color: var(--danger);
	}
	.empty {
		margin: 4px 0;
		display: flex;
		align-items: center;
		gap: 6px;
	}
	.info,
	.mini {
		min-height: 28px;
		padding: 0 8px;
		font-size: 0.8rem;
	}
	.info {
		width: 28px;
		padding: 0;
		border-radius: 50%;
		font-style: italic;
		font-family: Georgia, serif;
	}
	.links {
		display: flex;
		flex-wrap: wrap;
		gap: 6px 12px;
		align-items: center;
		margin: 4px 0;
	}
	a {
		color: var(--accent);
	}
	.facts,
	.attrs {
		display: grid;
		grid-template-columns: max-content 1fr;
		gap: 3px 12px;
		margin: 0;
	}
	.attrs {
		font-size: 0.8rem;
		padding: 4px 0;
		border-top: 1px solid var(--border);
	}
	.facts dt,
	.attrs dt {
		color: var(--text-2);
	}
	.facts dd,
	.attrs dd {
		margin: 0;
		overflow-wrap: anywhere;
	}
	details {
		margin: 8px 0;
	}
	summary {
		cursor: pointer;
		min-height: 32px;
		display: list-item;
		line-height: 32px;
	}
</style>
