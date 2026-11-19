<!-- Frozen copy of lib/chat/RichText.svelte (AIR-PLAN 3.2). Any stream can import it. -->
<!--
	Message text as safe tokens (lib/chat/richtext.ts). Each token is a text node or a fixed element.
	A chip shows only for a record in the refs of the message. The server sets the refs.
	A Markdown image and a URL outside the link allowlist show as plain text.
-->
<script lang="ts">
	import TempRate from '../components/TempRate.svelte';
	import RefChip from './RefChip.svelte';
	import type { EntityKind } from './links';
	import { parseBlocks, type Inline } from './richtext';
	import type { Ref } from './types';

	interface Props {
		text: string;
		refs?: Ref[];
		slugs?: Record<string, string>;
		/** Optional: open a record in the app. Return true when it is done, so the link does not navigate. */
		onref?: (type: EntityKind, id: number) => boolean;
	}
	let { text, refs = [], slugs = {}, onref }: Props = $props();

	let blocks = $derived(parseBlocks(text, location.origin));

	function refOf(type: string, id: number): Ref | undefined {
		return refs.find((r) => r.entity_type === type && r.entity_id === id);
	}
</script>

<!-- A link here is an app page with a query or an allowlisted outside host. resolve() takes neither. -->
<!-- eslint-disable svelte/no-navigation-without-resolve -->
{#snippet inline(tokens: Inline[])}
	{#each tokens as tok, i (i)}{#if tok.t === 'text'}{tok.text}{:else if tok.t === 'code'}<code>{tok.text}</code>{:else if tok.t === 'bold'}<strong>{@render inline(tok.children)}</strong>{:else if tok.t === 'temp'}<TempRate text={tok.text} tip={tok.tip} />{:else if tok.t === 'chip'}{@const ref = refOf(tok.type, tok.id)}{#if ref}<RefChip type={ref.entity_type} id={ref.entity_id} name={ref.name} slug={slugs[`${tok.type}:${tok.id}`] ?? null} onopen={onref} />{:else}{tok.raw}{/if}{:else if tok.internal}<a href={tok.href}>{tok.text}</a>{:else}<a href={tok.href} target="_blank" rel="noopener noreferrer">{tok.text}</a>{/if}{/each}
{/snippet}

<div class="rich" data-testid="rich">
	{#each blocks as block, i (i)}
		{#if block.t === 'p'}
			<p>{@render inline(block.inline)}</p>
		{:else if block.t === 'h'}
			<p class="h">{@render inline(block.inline)}</p>
		{:else if block.t === 'pre'}
			<pre>{block.text}</pre>
		{:else if block.ordered}
			<ol>
				{#each block.items as item, j (j)}<li>{@render inline(item)}</li>{/each}
			</ol>
		{:else}
			<ul>
				{#each block.items as item, j (j)}<li>{@render inline(item)}</li>{/each}
			</ul>
		{/if}
	{/each}
</div>

<style>
	.rich {
		overflow-wrap: anywhere;
		min-width: 0;
	}
	p {
		margin: 0 0 8px;
		white-space: pre-wrap;
	}
	p.h {
		font-weight: 700;
	}
	.rich > :last-child {
		margin-bottom: 0;
	}
	ul,
	ol {
		margin: 0 0 8px;
		padding-left: 22px;
	}
	li {
		margin-bottom: 2px;
	}
	code,
	pre {
		font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
		font-size: 0.9em;
		background: var(--surface-2);
		border-radius: 4px;
	}
	code {
		padding: 1px 4px;
	}
	pre {
		padding: 8px;
		margin: 0 0 8px;
		white-space: pre-wrap;
	}
	a {
		color: var(--accent);
	}
</style>
