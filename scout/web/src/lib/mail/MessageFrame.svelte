<!-- The body of one message. Work package M5b shows the text/plain part only, as text nodes.
     No message HTML reaches the page here. Work package M6 adds the sanitized HTML view in a sandboxed frame.

     Rules:
     - The text is never parsed as HTML.
     - A safe web address becomes a link that opens on a tap only, in a new tab, with no referrer.
     - A portal address stays plain text. With links = false (a Junk message), each address stays plain text. -->
<script lang="ts">
	import { linkSegments } from './text';

	let { text, hasHtml = false, truncated = false, links = true }: { text: string | null; hasHtml?: boolean; truncated?: boolean; links?: boolean } = $props();

	const segments = $derived(linkSegments(text, links));
</script>

{#snippet link(label: string, href: string)}
	<!-- An outside link on a tap only. linkSegments() checked the address. resolve() is for app routes. -->
	<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
	<a {href} target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">{label}</a>
{/snippet}

{#if text}
	<div class="body" data-mail-text>
		{#each segments as s, i (i)}{#if s.href}{@render link(s.text, s.href)}{:else}{s.text}{/if}{/each}
	</div>
	{#if truncated}<p class="muted small">Long message. The end is cut.</p>{/if}
{:else if hasHtml}
	<p class="muted small" title="The HTML view comes with a later release.">HTML message. No text part.</p>
{:else}
	<p class="muted small">No text.</p>
{/if}

<style>
	.body {
		white-space: pre-wrap;
		overflow-wrap: anywhere;
		word-break: break-word;
		line-height: 1.45;
	}
	.body a {
		color: var(--accent);
	}
	.small {
		font-size: 0.9rem;
		margin: 8px 0 0;
	}
</style>
