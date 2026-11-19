<!--
	Listing panel (PLAN.md section 9.4, work package UI-01): facts, ratings, proxy gallery, outside links,
	open houses, price and status history, detail text and the provenance drawer.
	- 2026-11-18: round icon buttons across the top (./ListingActions.svelte): thumb up and down, area report,
	  research, Add to Files and the outside links. The thumbs replace Favorite, Not for us, Visited and the stars.
	- Outside links open only on a tap, in a new tab, with no referrer. The page never loads a portal URL.
	- Z-02: the links "Open in Redfin" and "Open in Zillow" use the two link forms of ./links.ts.
	  A badge shows the Zillow subtype FSBO, auction or new construction.
	- Each text comes from the API as plain text. No value reaches the page as HTML.
	- AG-9: the tabs Details and Research. The Research tab shows the report of the research agent.
	  A status line under the facts shows the state of the research.
-->
<script lang="ts">
	import { tick } from 'svelte';
	import { api, errorText } from '../api';
	import ResearchStatus from '../candidates/ResearchStatus.svelte';
	import ListingClusters from '../cluster/ListingClusters.svelte';
	import MortgageLines from '../mortgage/MortgageLines.svelte';
	import MortgageSection from '../mortgage/MortgageSection.svelte';
	import { taxRatePct } from '../mortgage/calc';
	import { count, date, price } from '../format';
	import AreaReport from './AreaReport.svelte';
	import Gallery from './Gallery.svelte';
	import ListingActions from './ListingActions.svelte';
	import { subtypeBadge } from './links';
	import PropertyContext from './PropertyContext.svelte';
	import Provenance from './Provenance.svelte';
	import ResearchTab from './ResearchTab.svelte';
	import type { Listing, ListingEvent } from './types';

	interface Props {
		listingId: number;
		onclose: () => void;
		/** AG-9: a link /l/<id>?tab=research opens the Research tab. */
		startTab?: 'details' | 'research';
	}
	let { listingId, onclose, startTab = 'details' }: Props = $props();

	let tab = $state<'details' | 'research'>('details');
	let root = $state<HTMLElement | null>(null);
	let areaReport = $state<{ ask: () => void } | null>(null);

	/** The report button of the action bar: show the Details tab, then ask the area report section. */
	async function openReport() {
		tab = 'details';
		await tick();
		areaReport?.ask();
	}

	$effect(() => {
		void listingId;
		tab = startTab;
	});

	/** AG-9: a refs key of the report opens its panel in the Details tab. An unknown panel opens the facts. */
	async function openPanel(panel: string) {
		tab = 'details';
		await tick();
		const safe = panel.replace(/[^a-z0-9_]/g, '');
		const el = root?.querySelector(`[data-panel="${safe}"]`) ?? root?.querySelector('[data-panel="facts"]');
		el?.scrollIntoView({ block: 'start' });
		if (el instanceof HTMLElement) el.focus({ preventScroll: true });
	}

	let listing = $state<Listing | null>(null);
	let error = $state('');

	$effect(() => {
		const id = listingId;
		listing = null;
		error = '';
		const ctrl = new AbortController();
		api<Listing>(`/api/listings/${id}`, { signal: ctrl.signal })
			.then((r) => (listing = r))
			.catch((err) => {
				if (!ctrl.signal.aborted) error = errorText(err);
			});
		return () => ctrl.abort();
	});

	const STATUS_TEXT: Record<string, string> = {
		active: 'Active',
		coming_soon: 'Coming soon',
		pending: 'Pending',
		off_market: 'Off market',
		sold: 'Sold',
		unknown: 'Status unknown'
	};
	const EVENT_TEXT: Record<string, string> = {
		listed: 'Listed',
		price_change: 'Price change',
		status_change: 'Status change',
		off_market: 'Off market',
		relisted: 'Relisted',
		sold: 'Sold',
		alert: 'Alert'
	};

	function text(v: unknown): string {
		return v === null || v === undefined || v === '' ? '' : String(v);
	}

	function facts(l: Listing): string[] {
		return [
			count(l.beds, 'beds'),
			count(l.baths, 'baths'),
			count(l.sqft, 'sq ft'),
			count(l.lot_sqft, 'sq ft lot'),
			l.year_built ? `Built ${l.year_built}` : null,
			text(l.property_type).replace('_', ' ') || null
		].filter((x): x is string => !!x);
	}

	function daysOnMarket(l: Listing): number | null {
		if (typeof l.list_date !== 'string') return null;
		const d = new Date(`${l.list_date.slice(0, 10)}T00:00:00`);
		if (Number.isNaN(d.getTime())) return null;
		return Math.max(0, Math.floor((Date.now() - d.getTime()) / 86_400_000));
	}

	function when(v: string): string {
		const d = new Date(v);
		return Number.isNaN(d.getTime()) ? v : d.toLocaleString('en-US', { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
	}

	/** Future open houses from the events and the open_house_at field, sorted, no duplicates. */
	function openHouses(l: Listing): string[] {
		const now = Date.now();
		const all = l.events.filter((e) => e.kind === 'open_house').map((e) => e.at);
		if (typeof l.open_house_at === 'string') all.push(l.open_house_at);
		const future = all.filter((t, i) => Date.parse(t) >= now && all.indexOf(t) === i);
		return future.sort((a, b) => Date.parse(a) - Date.parse(b));
	}

	function history(l: Listing): ListingEvent[] {
		return l.events.filter((e) => e.kind !== 'open_house');
	}
</script>

<aside class="panel" aria-label="Listing details" data-testid="listing-panel" bind:this={root}>
	<button class="close" onclick={onclose} aria-label="Close">×</button>
	{#if error}
		<p class="error" role="alert">{error}</p>
	{:else if !listing}
		<p class="muted">Loading the listing…</p>
	{:else}
		{@const l = listing}
		{@const dom = daysOnMarket(l)}
		{@const opens = openHouses(l)}
		{@const badge = subtypeBadge(l)}
		<ListingActions listing={l} title={[text(l.address_line), l.unit ? `Unit ${text(l.unit)}` : '', text(l.city)].filter(Boolean).join(', ') || price(l.list_price)} onreport={openReport} onresearch={() => (tab = 'research')} />
		<p class="kind">{STATUS_TEXT[text(l.status)] ?? text(l.status)}{l.status_detail ? ` (${text(l.status_detail)})` : ''} · {text(l.source)}</p>
		<h2>{price(l.list_price)}</h2>
		<!-- Owner, 2026-11-18: the mortgage lines right under the price, always visible. -->
		<MortgageLines listingId={l.id} />
		<p class="addr">{[text(l.address_line), l.unit ? `Unit ${text(l.unit)}` : '', text(l.city), [text(l.state), text(l.postal_code)].filter(Boolean).join(' ')].filter(Boolean).join(', ')}</p>
		<p>{facts(l).join(' · ')}</p>
		{#if badge}<p class="badges"><span class="badge" data-testid="subtype-badge" data-subtype={badge.key} title={badge.title}>{badge.label}</span></p>{/if}
		{#if l.is_builder_plan}<p class="note">Builder plan: not a built home.</p>{/if}
		{#if l.in_band === false}<p class="note">Outside the price band (225,000 to 1,200,000 USD).</p>{/if}
		{#if l.data_note}<p class="note" data-testid="legacy-note">{text(l.data_note)}</p>{/if}

		<ResearchStatus listingId={l.id} onopen={() => (tab = 'research')} />

		<div class="ptabs" role="tablist" aria-label="Listing">
			<button role="tab" aria-selected={tab === 'details'} class:on={tab === 'details'} onclick={() => (tab = 'details')}>Details</button>
			<button role="tab" aria-selected={tab === 'research'} class:on={tab === 'research'} data-testid="tab-research" onclick={() => (tab = 'research')}>Research</button>
		</div>
		{#if tab === 'research'}
			<ResearchTab listingId={l.id} onref={openPanel} />
		{:else}

		<!-- AI-11b: "Inside cluster X" or the distance, for each saved cluster rule. -->
		<ListingClusters listingId={l.id} />

		<Gallery listingId={l.id} summary={l.photos} listing={l} onreport={openReport} onresearch={() => (tab = 'research')} />

		<!-- Owner, 2026-11-18: the monthly cost with the household mortgage defaults, right under the photos. -->
		<MortgageSection listingId={l.id} />

		{#if opens.length}
			<h3>Open houses</h3>
			<ul class="list" data-testid="open-houses">
				{#each opens as t (t)}<li>{when(t)}</li>{/each}
			</ul>
		{/if}

		<h3 data-panel="facts" tabindex="-1">Facts</h3>
		<dl class="facts">
			{#if l.list_date}<dt>Listed</dt><dd>{date(l.list_date)}{dom !== null ? ` (${dom} days on market)` : ''}</dd>{/if}
			{#if l.hoa_fee_monthly}<dt>HOA</dt><dd>{price(l.hoa_fee_monthly)} each month</dd>{/if}
			{#if l.mls_number}<dt>MLS</dt><dd>{text(l.mls_name)} {text(l.mls_number)}</dd>{/if}
			{#if l.listing_office || l.listing_agent}<dt>Listed by</dt><dd>{[text(l.listing_agent), text(l.listing_office)].filter(Boolean).join(', ')}</dd>{/if}
			<!-- The source stores a percent. A value outside 0.1 to 3 is not a rate (owner, 2026-11-18). 1.11 is a state placeholder. -->
			{#if taxRatePct(l.detail?.property_tax_rate) !== null}<dt>Tax rate</dt><dd>{taxRatePct(l.detail?.property_tax_rate)}%{Number(l.detail?.property_tax_rate) === 1.11 ? ' (state estimate)' : ''}</dd>{/if}
			{#if l.detail?.parcel_apn}<dt>Parcel</dt><dd class="mono">{l.detail.parcel_apn}</dd>{/if}
		</dl>
		{#if l.detail?.description}
			<h3>Description</h3>
			<p class="desc">{l.detail.description}</p>
		{/if}

		{#if history(l).length}
			<h3>History</h3>
			<ul class="list" data-testid="history">
				{#each history(l) as ev, i (i)}
					<li>{date(ev.at)}: {EVENT_TEXT[ev.kind] ?? ev.kind}{ev.price != null ? ` ${price(ev.price)}` : ''}{ev.status ? ` (${ev.status})` : ''}</li>
				{/each}
			</ul>
		{/if}


		<!-- PC-9: insurance estimate, tax lines, hazards and the permit portal link. Stored values only. -->
		<PropertyContext listingId={l.id} />

		<!-- AI-8b: the area report. The map draws its parcel polygon and items while the panel is open. -->
		<AreaReport listingId={l.id} bind:this={areaReport} />

		<Provenance listingId={l.id} />
		{/if}
		{#if l.detail?.mls_disclaimer}<p class="muted fine">{l.detail.mls_disclaimer}</p>{/if}
	{/if}
</aside>

<style>
	.panel {
		position: absolute;
		z-index: 15;
		background: var(--surface);
		box-shadow: var(--shadow);
		padding: 16px;
		overflow-y: auto;
		overscroll-behavior: contain;
		left: 8px;
		right: 8px;
		/* The map page sets --drive-h to the height of the Drive overlay. The panel stays above it. */
		bottom: calc(8px + var(--drive-h, 0px));
		max-height: 62%;
		border-radius: var(--radius);
	}
	@media (min-width: 800px) {
		.panel {
			left: auto;
			right: calc(8px + var(--files-w, 0px));
			/* The same top and bottom edges as the File window (lib/files/FileView.svelte). */
			top: calc(64px + var(--safe-top));
			bottom: calc(16px + var(--drive-h, 0px));
			width: var(--listing-w, 380px);
			border-radius: 16px;
			max-height: none;
			animation: panel-in 0.2s ease-out;
		}
		@keyframes panel-in {
			from {
				transform: translateX(32px);
				opacity: 0.6;
			}
		}
	}
	@media (min-width: 800px) and (prefers-reduced-motion: reduce) {
		.panel {
			animation: none;
		}
	}
	.close {
		position: absolute;
		top: 4px;
		right: 4px;
		width: var(--touch);
		padding: 0;
		border: none;
		background: none;
		font-size: 1.6rem;
	}
	.ptabs {
		display: flex;
		gap: 4px;
		border-bottom: 1px solid var(--border);
		margin: 8px 0;
	}
	.ptabs button {
		border: none;
		background: none;
		border-radius: 0;
		border-bottom: 3px solid transparent;
		padding: 0 12px;
	}
	.ptabs button.on {
		border-bottom-color: var(--accent);
		color: var(--accent);
		font-weight: 600;
	}
	.kind {
		color: var(--text-2);
		font-size: 0.85rem;
		margin: 0 0 4px;
	}
	h2 {
		padding-right: 40px;
		margin-bottom: 4px;
	}
	h3 {
		font-size: 1rem;
		margin: 16px 0 6px;
	}
	.addr {
		margin: 0 0 4px;
	}
	.badges {
		margin: 6px 0;
	}
	.badge {
		display: inline-block;
		padding: 2px 8px;
		border: 1px solid var(--accent);
		border-radius: 999px;
		color: var(--accent);
		font-size: 0.8rem;
		font-weight: 600;
	}
	.list {
		padding-left: 18px;
		font-size: 0.9rem;
		margin: 0;
	}
	.facts {
		display: grid;
		grid-template-columns: max-content 1fr;
		gap: 4px 12px;
		font-size: 0.9rem;
		margin: 0;
	}
	.facts dt {
		color: var(--text-2);
	}
	.facts dd {
		margin: 0;
	}
	.desc {
		white-space: pre-line;
		font-size: 0.9rem;
	}
	.fine {
		font-size: 0.75rem;
	}
</style>
