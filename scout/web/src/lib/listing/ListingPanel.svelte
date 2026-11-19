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
	import MortgageSection from '../mortgage/MortgageSection.svelte';
	import { date, price } from '../format';
	import AreaReport from './AreaReport.svelte';
	import Gallery from './Gallery.svelte';
	import ListingFacts from './ListingFacts.svelte';
	import ListingHead from './ListingHead.svelte';
	import ListingTabBar from './ListingTabBar.svelte';
	import PropertyContext from './PropertyContext.svelte';
	import Provenance from './Provenance.svelte';
	import { watchRefresh } from './refresh';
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
	let tabBar = $state<{ reveal: () => void } | null>(null);

	/** The round Research button: show the Research tab and scroll the tabs into view. */
	async function showResearch() {
		tab = 'research';
		await tick();
		tabBar?.reveal();
	}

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
	// Detail refresh: true while a refresh waits. version reloads the photo grid after the refresh.
	let refreshing = $state(false);
	let version = $state(0);

	$effect(() => {
		const id = listingId;
		listing = null;
		error = '';
		refreshing = false;
		const ctrl = new AbortController();
		api<Listing>(`/api/listings/${id}`, { signal: ctrl.signal })
			.then((r) => {
				listing = r;
				void watchRefresh(id, ctrl.signal, (b) => (refreshing = b)).then(async (done) => {
					if (!done || ctrl.signal.aborted) return;
					listing = await api<Listing>(`/api/listings/${id}`, { signal: ctrl.signal }).catch(() => listing);
					version += 1;
				});
			})
			.catch((err) => {
				if (!ctrl.signal.aborted) error = errorText(err);
			});
		return () => ctrl.abort();
	});

	const EVENT_TEXT: Record<string, string> = {
		listed: 'Listed',
		price_change: 'Price change',
		status_change: 'Status change',
		off_market: 'Off market',
		relisted: 'Relisted',
		sold: 'Sold',
		alert: 'Alert'
	};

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
		{@const opens = openHouses(l)}
		<!-- The round buttons, the price, the mortgage lines, the address and the facts line (shared with the photo overlay). -->
		<ListingHead listing={l} onreport={openReport} onresearch={showResearch} />

		<ResearchStatus listingId={l.id} onopen={showResearch} />

		<ListingTabBar bind:tab bind:this={tabBar} />
		{#if tab === 'research'}
			<ResearchTab listingId={l.id} onref={openPanel} />
		{:else}

		<!-- AI-11b: "Inside cluster X" or the distance, for each saved cluster rule. -->
		<ListingClusters listingId={l.id} />

		{#if refreshing}<p class="muted" title="Getting new photos and facts">Refreshing…</p>{/if}
		{#key version}
			<Gallery listingId={l.id} summary={l.photos} listing={l} onreport={openReport} onref={openPanel} />
		{/key}

		<!-- Owner, 2026-11-18: the monthly cost with the household mortgage defaults, right under the photos. -->
		<MortgageSection listingId={l.id} />

		{#if opens.length}
			<h3>Open houses</h3>
			<ul class="list" data-testid="open-houses">
				{#each opens as t (t)}<li>{when(t)}</li>{/each}
			</ul>
		{/if}

		<!-- The facts list and the description (shared with the photo overlay). -->
		<ListingFacts listing={l} />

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
	h3 {
		font-size: 1rem;
		margin: 16px 0 6px;
	}
	.list {
		padding-left: 18px;
		font-size: 0.9rem;
		margin: 0;
	}
	.fine {
		font-size: 0.75rem;
	}
</style>
