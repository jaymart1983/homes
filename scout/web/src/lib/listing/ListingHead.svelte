<!--
	The head of a listing (owner, 2026-11-18): the round action buttons (./ListingActions.svelte), the status and
	the source, the price, the two mortgage lines (../mortgage/MortgageLines.svelte), the address, the facts line,
	the Zillow subtype badge and the notes. The listing panel and the photo overlay data column both show it.
	Each text is plain text from the API.
-->
<script lang="ts">
	import MortgageLines from '../mortgage/MortgageLines.svelte';
	import { price } from '../format';
	import ListingActions from './ListingActions.svelte';
	import { subtypeBadge } from './links';
	import { factList, shortTitle, text } from './listingText';
	import { addressLine, statusText } from './photoRoll';
	import type { Listing } from './types';

	interface Props {
		listing: Listing;
		onreport: () => void;
		onresearch: () => void;
		/** The photo overlay: an action that opens another panel or window closes the overlay first. */
		leave?: (action: () => void) => void;
	}
	let { listing, onreport, onresearch, leave }: Props = $props();

	let l = $derived(listing);
	let badge = $derived(subtypeBadge(l));
</script>

<ListingActions listing={l} title={shortTitle(l) || price(l.list_price)} {onreport} {onresearch} {leave} />
<p class="kind">{statusText(l.status)}{l.status_detail ? ` (${text(l.status_detail)})` : ''} · {text(l.source)}</p>
<h2>{price(l.list_price)}</h2>
<!-- Owner, 2026-11-18: the mortgage lines right under the price, always visible. -->
<MortgageLines listingId={l.id} />
<p class="addr" data-testid="listing-address">{addressLine(l)}</p>
<p>{factList(l).join(' · ')}</p>
{#if badge}<p class="badges"><span class="badge" data-testid="subtype-badge" data-subtype={badge.key} title={badge.title}>{badge.label}</span></p>{/if}
{#if l.is_builder_plan}<p class="note">Builder plan: not a built home.</p>{/if}
{#if l.in_band === false}<p class="note">Outside the price band (225,000 to 1,200,000 USD).</p>{/if}
{#if l.data_note}<p class="note" data-testid="legacy-note">{text(l.data_note)}</p>{/if}

<style>
	.kind {
		color: var(--text-2);
		font-size: 0.85rem;
		margin: 0 0 4px;
	}
	h2 {
		padding-right: 40px;
		margin-bottom: 4px;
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
</style>
