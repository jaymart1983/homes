<!--
	The Facts list and the Description of a listing. The listing panel and the photo overlay data column both show it.
	The heading has data-panel="facts", so a research ref can scroll to it. Each text is plain text from the API.
-->
<script lang="ts">
	import { date, price } from '../format';
	import { taxRatePct } from '../mortgage/calc';
	import { daysOnMarket, text } from './listingText';
	import type { Listing } from './types';

	let { listing }: { listing: Listing } = $props();

	let l = $derived(listing);
	let dom = $derived(daysOnMarket(l.list_date));
	let tax = $derived(taxRatePct(l.detail?.property_tax_rate));
</script>

<h3 data-panel="facts" tabindex="-1">Facts</h3>
<dl class="facts">
	{#if l.list_date}<dt>Listed</dt><dd>{date(l.list_date)}{dom !== null ? ` (${dom} days on market)` : ''}</dd>{/if}
	{#if l.hoa_fee_monthly}<dt>HOA</dt><dd>{price(l.hoa_fee_monthly)} each month</dd>{/if}
	{#if l.mls_number}<dt>MLS</dt><dd>{text(l.mls_name)} {text(l.mls_number)}</dd>{/if}
	{#if l.listing_office || l.listing_agent}<dt>Listed by</dt><dd>{[text(l.listing_agent), text(l.listing_office)].filter(Boolean).join(', ')}</dd>{/if}
	<!-- The source stores a percent. A value outside 0.1 to 3 is not a rate (owner, 2026-11-18). 1.11 is a state placeholder. -->
	{#if tax !== null}<dt>Tax rate</dt><dd>{tax}%{Number(l.detail?.property_tax_rate) === 1.11 ? ' (state estimate)' : ''}</dd>{/if}
	{#if l.detail?.parcel_apn}<dt>Parcel</dt><dd class="mono">{l.detail.parcel_apn}</dd>{/if}
</dl>
{#if l.detail?.description}
	<h3>Description</h3>
	<p class="desc">{l.detail.description}</p>
{/if}

<style>
	h3 {
		font-size: 1rem;
		margin: 16px 0 6px;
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
