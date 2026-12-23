<!--
	Property context section of the listing panel (work package PC-9, subsystem-property-context.md 6.6).
	- It shows the insurance estimate with its label, range, status, the Redfin value and separate flood
	  and earthquake lines. It also shows the tax lines, the hazards and the permit portal link.
	- The request reads stored rows only. A tap sends no outside request. The worker calculates the values.
	- Each link opens only on a tap, in a new tab, with no referrer. A listing portal URL stays plain text.
	- Each text comes from the API as plain text. No value reaches the page as HTML.
	- The page text is short. Each explanation is in a tooltip, behind an info button or in a closed drawer.
-->
<script lang="ts">
	import { onDestroy } from 'svelte';
	import { errorText } from '../api';
	import { date, price } from '../format';
	import { linkHost, safeExternal } from '../place/links';
	import { factorText, hazardRows, inputRows, lineText, loadPropertyContext, permitLabel, taxTip, type PropertyContext } from './propertyContext';

	let { listingId }: { listingId: number } = $props();

	let ctx = $state<PropertyContext | null>(null);
	let error = $state('');
	let showRangeInfo = $state(false);
	let showFloodInfo = $state(false);
	let copied = $state(false);

	const ctrl = new AbortController();

	$effect(() => {
		// A new listing gets a new component (the panel has a key). This effect runs one time.
		loadPropertyContext(listingId, ctrl.signal)
			.then((r) => (ctx = r))
			.catch((err) => {
				if (!ctrl.signal.aborted) error = errorText(err);
			});
	});

	onDestroy(() => ctrl.abort());

	async function copyApn(apn: string): Promise<void> {
		try {
			await navigator.clipboard.writeText(apn);
			copied = true;
			setTimeout(() => (copied = false), 2000);
		} catch {
			// The parcel number stays on the page as text. The person can select it.
		}
	}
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

<section class="context" data-testid="property-context">
	{#if error}
		<h3>Insurance estimate (not a quote)</h3>
		<p class="error small" role="alert">{error}</p>
	{:else if ctx}
		{@const ins = ctx.insurance}
		{@const m = ins.model}
		{@const hazards = hazardRows(ctx)}
		<h3 data-testid="insurance-title">
			{ins.title}
			{#if ins.label}<span class="tag warn" data-testid="insurance-label">{ins.label}</span>{/if}
		</h3>
		<p class="status" data-testid="insurance-status">{ins.status}</p>

		{#if ins.redfin.role === 'primary'}
			<p class="value" data-testid="insurance-primary">{ins.redfin.text}</p>
		{/if}
		{#if m}
			<p class={m.role === 'primary' ? 'value' : 'line'} data-testid="insurance-range">
				{m.range_short}
				<button class="info" aria-label="About this range" aria-expanded={showRangeInfo} title={m.range_note} onclick={() => (showRangeInfo = !showRangeInfo)}>i</button>
			</p>
			{#if showRangeInfo}<p class="note small" role="note" data-testid="insurance-range-note">{m.range_note} {m.mid_text}</p>{/if}
		{:else}
			<p class="line" data-testid="insurance-none">{ins.headline}</p>
		{/if}
		{#if ins.redfin.role !== 'primary'}
			<p class="line" data-testid="insurance-redfin">{ins.redfin.text}</p>
		{/if}

		<p class="line" data-testid="insurance-flood">
			{ins.flood.text}
			{#if ins.flood.required_text}<span class="tag warn">{ins.flood.required_text}</span>{/if}
			{#if ins.flood.note}
				<button class="info" aria-label="About the flood values" aria-expanded={showFloodInfo} title={ins.flood.note} onclick={() => (showFloodInfo = !showFloodInfo)}>i</button>
			{/if}
		</p>
		{#if ins.flood.value_text}<p class="muted small sub" data-testid="insurance-flood-value">{ins.flood.value_text}</p>{/if}
		{#if showFloodInfo && ins.flood.note}<p class="note small" role="note">{ins.flood.note}</p>{/if}
		<p class="line" data-testid="insurance-earthquake">{ins.earthquake.text}</p>

		{#if ins.quotes.length}
			<details data-testid="insurance-quotes">
				<summary>Quotes ({ins.quotes.length})</summary>
				<ul class="plain small">
					{#each ins.quotes as q (q.id)}
						<li>{[q.carrier, lineText(q.line), q.premium === null ? null : price(q.premium), date(q.quoted_on)].filter(Boolean).join(' · ')}</li>
					{/each}
				</ul>
			</details>
		{/if}
		<details class="drawer" data-testid="insurance-detail">
			<summary>How it is calculated</summary>
			{#if m}<p class="small">{m.mid_text}</p>{/if}
			{#if inputRows(ins.detail).length}
				<dl class="facts small">
					{#each inputRows(ins.detail) as r (r.label)}<dt>{r.label}</dt><dd>{r.value}</dd>{/each}
				</dl>
			{/if}
			{#if ins.detail.factors.length || ins.k_area !== null}
				<h5>Factors</h5>
				<ul class="plain small">
					{#each ins.detail.factors as f (f.key)}<li>{factorText(f)}</li>{/each}
					{#if ins.k_area !== null}<li>Calibration × {ins.k_area}</li>{/if}
				</ul>
			{/if}
			{#each ins.detail.notes as n (n)}<p class="small">{n}</p>{/each}
			<h5>Sources</h5>
			<ul class="plain small">
				{#each ins.detail.sources as s (s.key)}
					{@const url = safeExternal(s.url)}
					<li>{#if url}{@render outside(url, s.name)}{:else}{s.name}{/if}</li>
				{/each}
			</ul>
			<h5>Reference house</h5>
			<p class="small">{ins.detail.reference_scenario}</p>
			<h5>Assumptions</h5>
			<ul class="small bullets">
				{#each ins.detail.assumptions as a (a)}<li>{a}</li>{/each}
			</ul>
		</details>

		<h3>Taxes</h3>
		<p class="line" data-testid="tax-current">{ctx.tax.current_owner.text}</p>
		<p class="line" data-testid="tax-new" title={taxTip(ctx.tax.new_owner)}>{ctx.tax.new_owner.text}</p>
		{#if ctx.tax.treasurer}
			{@const url = safeExternal(ctx.tax.treasurer.url)}
			{#if url}<p class="links small">{@render outside(url, ctx.tax.treasurer.name)}</p>{/if}
		{/if}

		{#if hazards.length}
			<h3>Hazards and transit</h3>
			<dl class="facts" data-testid="hazards">
				{#each hazards as r (r.label)}<dt title={r.tip}>{r.label}</dt><dd>{r.value}</dd>{/each}
			</dl>
		{/if}

		{#if ctx.permit_links.length || ctx.parcel.apn}
			<h3>Permits</h3>
			<p class="links small" data-testid="context-permit-links">
				{#each ctx.permit_links as l (`${l.area_name}:${l.kind}`)}
					{@const url = safeExternal(l.search_url) ?? safeExternal(l.url)}
					{#if url}{@render outside(url, permitLabel(l))}{/if}
				{/each}
				{#if ctx.parcel.apn}
					{@const apn = ctx.parcel.apn}
					<span class="mono" data-testid="context-apn">{apn}</span>
					<button class="mini" onclick={() => copyApn(apn)} title="Copy the parcel number.">{copied ? 'Copied' : 'Copy'}</button>
				{/if}
			</p>
		{/if}
	{/if}
</section>

<style>
	.context {
		font-size: 0.9rem;
	}
	h3 {
		font-size: 1rem;
		margin: 16px 0 6px;
	}
	h5 {
		font-size: 0.85rem;
		margin: 8px 0 2px;
	}
	.status {
		margin: 0 0 6px;
		color: var(--text-2);
		font-size: 0.82rem;
	}
	.value,
	.line {
		margin: 4px 0;
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 6px;
	}
	.value {
		font-weight: 600;
	}
	.sub {
		margin: 0 0 4px;
	}
	.small {
		font-size: 0.82rem;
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
		font-weight: 400;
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
	.facts {
		display: grid;
		grid-template-columns: max-content 1fr;
		gap: 3px 12px;
		margin: 0;
	}
	.facts dt {
		color: var(--text-2);
	}
	.facts dd {
		margin: 0;
		overflow-wrap: anywhere;
	}
	.plain {
		list-style: none;
		padding: 0;
		margin: 0;
	}
	.plain li {
		padding: 3px 0;
	}
	.bullets {
		padding-left: 18px;
		margin: 0;
	}
	details {
		margin: 6px 0;
	}
	summary {
		cursor: pointer;
		min-height: 32px;
		display: list-item;
		line-height: 32px;
	}
</style>
