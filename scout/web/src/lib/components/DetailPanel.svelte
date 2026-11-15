<!--
	Detail panel for a listing, a campground or Plan note pins. Text only: no photo and no portal link in phase 0.
	CH-9: the listing panel and the place panel have a Plan section with the notes of the context function.
-->
<script lang="ts">
	import { api, errorText } from '../api';
	import { count, date, price } from '../format';
	import { LEGACY_NOTE } from '../map/config';
	import type { Selection } from '../map/types';
	import PlanPins from '../plan/PlanPins.svelte';
	import PlanSection from '../plan/PlanSection.svelte';

	interface ListingEvent {
		at: string;
		kind: string;
		price: number | null;
		status: string | null;
		source: string;
	}
	type Listing = Record<string, unknown> & { id: number; events: ListingEvent[] };

	interface Props {
		selection: Selection;
		onclose: () => void;
	}
	let { selection, onclose }: Props = $props();

	let listing = $state<Listing | null>(null);
	let error = $state('');

	$effect(() => {
		const s = selection;
		listing = null;
		error = '';
		if (s.kind !== 'listing') return;
		const ctrl = new AbortController();
		api<Listing>(`/api/listings/${s.id}`, { signal: ctrl.signal })
			.then((r) => (listing = r))
			.catch((err) => {
				if (!ctrl.signal.aborted) error = errorText(err);
			});
		return () => ctrl.abort();
	});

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
			text(l.property_type) || null
		].filter((x): x is string => !!x);
	}
</script>

<aside class="panel" aria-label="Details" data-testid="detail-panel">
	<button class="close" onclick={onclose} aria-label="Close">×</button>
	{#if selection.kind === 'campground'}
		{@const p = selection.properties}
		<p class="kind">Campground</p>
		<h2>{text(p.name) || 'Campground'}</h2>
		{#if p.address_line || p.city}<p>{[text(p.address_line), text(p.city), text(p.state)].filter(Boolean).join(', ')}</p>{/if}
		{#if p.phone}<p>Phone: {text(p.phone)}</p>{/if}
		{#if p.website}<p class="mono small">Website: {text(p.website)}</p>{/if}
		{#if p.legacy}<p class="note">{LEGACY_NOTE}</p>{/if}
		{#if typeof p.id === 'number'}<PlanSection type="place" id={p.id} />{/if}
	{:else if selection.kind === 'plan_notes'}
		<PlanPins notes={selection.notes} />
	{:else if error}
		<p class="error" role="alert">{error}</p>
	{:else if !listing}
		<p class="muted">Loading the listing…</p>
	{:else}
		<p class="kind">{text(listing.status) || 'unknown'} · {text(listing.source)}</p>
		<h2>{price(listing.list_price)}</h2>
		<p>{[text(listing.address_line), text(listing.unit), text(listing.city), text(listing.state), text(listing.postal_code)].filter(Boolean).join(', ')}</p>
		<p>{facts(listing).join(' · ')}</p>
		{#if listing.data_note}<p class="note" data-testid="legacy-note">{text(listing.data_note)}</p>{/if}
		{#if listing.hoa_fee_monthly}<p>HOA: {price(listing.hoa_fee_monthly)} each month</p>{/if}
		{#if listing.list_date}<p>Listed: {date(listing.list_date)}</p>{/if}
		{#if listing.mls_number}<p>MLS: {text(listing.mls_name)} {text(listing.mls_number)}</p>{/if}
		{#if listing.events.length}
			<h3>History</h3>
			<ul class="events">
				{#each listing.events as ev, i (i)}
					<li>{date(ev.at)}: {ev.kind}{ev.price != null ? ` ${price(ev.price)}` : ''}{ev.status ? ` (${ev.status})` : ''}</li>
				{/each}
			</ul>
		{/if}
		<PlanSection type="listing" id={listing.id} />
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
		left: 8px;
		right: 8px;
		bottom: 8px;
		max-height: 55%;
		border-radius: var(--radius);
	}
	@media (min-width: 800px) {
		.panel {
			left: auto;
			right: 12px;
			top: 72px;
			bottom: 12px;
			width: 360px;
			max-height: none;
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
	.kind {
		color: var(--text-2);
		font-size: 0.85rem;
		margin: 0 0 4px;
		text-transform: capitalize;
	}
	.events {
		padding-left: 18px;
		font-size: 0.9rem;
	}
	.small {
		font-size: 0.85rem;
	}
	h2 {
		padding-right: 40px;
	}
</style>
