<!--
	The listing data column of the photo overlay (./PhotoOverlay.svelte, owner 2026-11-18): the round action buttons
	of the listing panel (./ListingActions.svelte), the status, the price, the address, beds · baths · sq ft,
	the facts and the description. Each text is plain text from the API.
	The listing panel (./ListingPanel.svelte) can use this component for its head and facts later.
-->
<script lang="ts">
	import { count, date, price } from '../format';
	import ListingActions from './ListingActions.svelte';
	import { subtypeBadge } from './links';
	import { addressLine, statusText } from './photoRoll';
	import type { Listing } from './types';

	interface Props {
		listing: Listing;
		onreport: () => void;
		onresearch: () => void;
		/** An action that opens another panel or window: close the overlay first, then run it. */
		leave: (action: () => void) => void;
	}
	let { listing, onreport, onresearch, leave }: Props = $props();

	function text(v: unknown): string {
		return v === null || v === undefined || v === '' ? '' : String(v);
	}

	function facts(l: Listing): string[] {
		return [
			count(l.beds, 'beds'),
			count(l.baths, 'baths'),
			count(l.sqft, 'sq ft'),
			count(l.lot_sqft, 'sq ft lot'),
			l.year_built ? `Built ${text(l.year_built)}` : null,
			text(l.property_type).replace('_', ' ') || null
		].filter((x): x is string => !!x);
	}

	function daysOnMarket(l: Listing): number | null {
		if (typeof l.list_date !== 'string') return null;
		const d = new Date(`${l.list_date.slice(0, 10)}T00:00:00`);
		if (Number.isNaN(d.getTime())) return null;
		return Math.max(0, Math.floor((Date.now() - d.getTime()) / 86_400_000));
	}

	let l = $derived(listing);
	let title = $derived([text(l.address_line), l.unit ? `Unit ${text(l.unit)}` : '', text(l.city)].filter(Boolean).join(', ') || price(l.list_price));
	let dom = $derived(daysOnMarket(l));
	let badge = $derived(subtypeBadge(l));
</script>

<div class="summary" data-testid="listing-summary">
	<ListingActions listing={l} {title} {onreport} {onresearch} {leave} />
	<p class="kind">{statusText(l.status)}{l.status_detail ? ` (${text(l.status_detail)})` : ''}</p>
	<h2>{price(l.list_price)}</h2>
	<p class="addr" data-testid="summary-address">{addressLine(l)}</p>
	<p>{facts(l).join(' · ')}</p>
	{#if badge}<p><span class="badge" title={badge.title}>{badge.label}</span></p>{/if}

	<h3>Facts</h3>
	<dl class="facts">
		{#if l.list_date}<dt>Listed</dt><dd>{date(l.list_date)}{dom !== null ? ` (${dom} days on market)` : ''}</dd>{/if}
		{#if l.hoa_fee_monthly}<dt>HOA</dt><dd>{price(l.hoa_fee_monthly)} each month</dd>{/if}
		{#if l.mls_number}<dt>MLS</dt><dd>{text(l.mls_name)} {text(l.mls_number)}</dd>{/if}
		{#if l.listing_office || l.listing_agent}<dt>Listed by</dt><dd>{[text(l.listing_agent), text(l.listing_office)].filter(Boolean).join(', ')}</dd>{/if}
		{#if l.detail?.property_tax_rate}<dt>Tax rate</dt><dd>{l.detail.property_tax_rate}%</dd>{/if}
		{#if l.detail?.parcel_apn}<dt>Parcel</dt><dd class="mono">{l.detail.parcel_apn}</dd>{/if}
	</dl>
	{#if l.detail?.description}
		<h3>Description</h3>
		<p class="desc">{l.detail.description}</p>
	{/if}
</div>

<style>
	.kind {
		color: var(--text-2);
		font-size: 0.85rem;
		margin: 8px 0 4px;
	}
	h2 {
		margin: 0 0 4px;
	}
	h3 {
		font-size: 1rem;
		margin: 16px 0 6px;
	}
	.addr {
		margin: 0 0 4px;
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
</style>
