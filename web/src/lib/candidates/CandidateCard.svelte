<!--
	One card of the candidate inbox (subsystem-ai-agents.md section 8.1, work package AG-9).
	- One chip for each criterion: green yes, amber unclear, grey not shown, red no.
	- A tap on a chip opens the evidence gallery. Each chip has a "Wrong" toggle.
	- The fixed label "AI finding. Check the photo." is on each card.
	- Each text comes from the API as plain text. No value reaches the page as HTML.
-->
<script lang="ts">
	import { resolve } from '$app/paths';
	import { count, date, price } from '../format';
	import { proxyImage } from '../listing/links';
	import { session } from '../session.svelte';
	import { CARD_LABEL, chipText, reasonText, VERDICT_TEXT, type CandidateItem, type CandidateState, type Chip } from './candidates';

	interface Props {
		item: CandidateItem;
		busy: boolean;
		onstate: (state: CandidateState) => void;
		onchip: (chip: Chip) => void;
		onwrong: (chip: Chip) => void;
	}
	let { item, busy, onstate, onchip, onwrong }: Props = $props();

	let l = $derived(item.listing);
	let cover = $derived(proxyImage(item.cover?.medium));
	let facts = $derived([count(l.beds, 'beds'), count(l.baths, 'baths'), count(l.sqft, 'sq ft')].filter(Boolean).join(' · '));
	let address = $derived([l.address_line, l.unit ? `Unit ${l.unit}` : '', l.city].filter(Boolean).join(', '));
	let others = $derived(item.marks.filter((m) => m.user_id !== session.user?.id && (m.is_favorite || m.dismissed)));
	let weak = $derived(item.candidate_id === null);
</script>

<article class="card cand" data-testid="candidate-card" data-listing={l.id}>
	<div class="top">
		{#if cover}
			<img class="cover" src={cover} alt="Front of the listing" loading="lazy" referrerpolicy="no-referrer" />
		{:else}
			<div class="cover none muted">No photo</div>
		{/if}
		<div class="facts">
			<p class="price">{price(l.list_price)}</p>
			<p>{facts}</p>
			<p>{address}</p>
			<p class="muted small">
				{[l.area, l.list_date ? `Listed ${date(l.list_date)}` : '', reasonText(item.reason)].filter(Boolean).join(' · ')}
			</p>
			<p class="tags">
				{#if weak}<span class="tag" data-testid="tag-weak">{item.result === 'low_score' ? 'Low score' : 'Weak match'}</span>{/if}
				{#if !item.verified}<span class="tag" data-testid="tag-screen-only">Screen only</span>{/if}
				{#if item.not_shown}<span class="tag" data-testid="tag-not-shown">Not shown</span>{/if}
				{#if item.saved_search_name}<span class="muted small">{item.saved_search_name}</span>{/if}
			</p>
		</div>
	</div>

	<ul class="chips" aria-label="Criteria">
		{#each item.chips as c (c.finding_id)}
			<li>
				<button class="chip" data-testid="chip" data-verdict={c.verdict} title={c.reason} aria-label={chipText(c)} onclick={() => onchip(c)}>
					{c.label}{c.photo_removed ? ' · photo removed' : ''}
					<span class="sr">: {VERDICT_TEXT[c.verdict]}</span>
				</button>
				<button class="wrong" class:on={c.my_feedback === 'wrong'} data-testid="chip-wrong" aria-pressed={c.my_feedback === 'wrong'} aria-label={`Wrong: ${c.label}`} disabled={busy} onclick={() => onwrong(c)}>Wrong</button>
			</li>
		{:else}
			<li class="muted small">No findings.</li>
		{/each}
	</ul>

	<div class="row">
		{#if item.state !== 'favorite'}
			<button data-testid="btn-favorite" disabled={busy} onclick={() => onstate('favorite')}>☆ Favorite</button>
		{/if}
		{#if !weak && item.state !== 'not_for_us'}
			<button data-testid="btn-not-for-us" disabled={busy} onclick={() => onstate('not_for_us')}>Not for us</button>
		{/if}
		{#if item.state === 'favorite' || item.state === 'not_for_us'}
			<button data-testid="btn-new" disabled={busy} onclick={() => onstate('new')}>Back to New</button>
		{/if}
		<!-- The path comes from resolve(). The query names the listing to open. -->
		<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
		<a class="open" href={`${resolve('/')}?listing=${l.id}`}>Open the listing</a>
	</div>
	{#if item.research}<p class="small status" data-testid="research-status" role="status">{item.research.text}</p>{/if}
	{#if item.decided_by}<p class="muted small">Decided by {item.decided_by}{item.decided_at ? ` on ${date(item.decided_at)}` : ''}</p>{/if}
	{#each others as m (m.user_id)}
		<p class="muted small">{m.user_name}: {m.is_favorite ? 'favorite' : 'not for us'}</p>
	{/each}
	<p class="label" data-testid="card-label">{CARD_LABEL}</p>
</article>

<style>
	.top {
		display: flex;
		gap: 12px;
	}
	.cover {
		width: 120px;
		height: 90px;
		flex: none;
		object-fit: cover;
		border-radius: 6px;
		background: var(--surface-2);
	}
	.cover.none {
		display: flex;
		align-items: center;
		justify-content: center;
		font-size: 0.8rem;
	}
	.facts {
		min-width: 0;
	}
	.facts p {
		margin: 0 0 2px;
	}
	.price {
		font-weight: 700;
		font-size: 1.1rem;
	}
	.tags {
		display: flex;
		flex-wrap: wrap;
		gap: 6px;
		align-items: center;
	}
	.tag {
		border: 1px solid var(--border);
		border-radius: 999px;
		padding: 0 8px;
		font-size: 0.8rem;
	}
	.chips {
		list-style: none;
		padding: 0;
		margin: 12px 0;
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
	}
	.chips li {
		display: flex;
		align-items: stretch;
	}
	.chip {
		border: none;
		border-radius: 999px 0 0 999px;
		padding: 0 12px;
		color: #ffffff;
		font-size: 0.9rem;
		text-align: left;
	}
	.chip[data-verdict='yes'] {
		background: #2e7d32;
	}
	.chip[data-verdict='unclear'] {
		background: #b26a00;
	}
	.chip[data-verdict='not_shown'] {
		background: #6b7280;
	}
	.chip[data-verdict='no'] {
		background: #b3261e;
	}
	.wrong {
		border-radius: 0 999px 999px 0;
		border-left: none;
		padding: 0 10px;
		font-size: 0.8rem;
	}
	.wrong.on {
		background: var(--warn-bg);
		color: var(--warn-text);
		font-weight: 600;
	}
	.sr {
		position: absolute;
		width: 1px;
		height: 1px;
		overflow: hidden;
		clip-path: inset(50%);
	}
	.row {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
		align-items: center;
	}
	.open {
		margin-left: auto;
		font-size: 0.9rem;
	}
	.small {
		font-size: 0.85rem;
		margin: 6px 0 0;
	}
	.status {
		color: var(--accent);
	}
	.label {
		margin: 10px 0 0;
		font-size: 0.8rem;
		color: var(--text-2);
		border-top: 1px solid var(--border);
		padding-top: 8px;
	}
</style>
