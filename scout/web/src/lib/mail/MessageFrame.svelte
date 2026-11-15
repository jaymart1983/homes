<!-- The body of one message.
     - The text/plain part shows as text nodes. The text is never parsed as HTML.
     - A safe web address in the text becomes a link that opens on a tap only, in a new tab, with no referrer.
     - A portal address stays plain text. With links = false (a Junk message), each address stays plain text.
     - An HTML part shows in the sandboxed frame of HtmlFrame.svelte (work package M6). No message HTML
       reaches the page itself. The backend removes each link address from the HTML of a Junk message.
     - When the backend has no safe HTML for the message, the text part shows. -->
<script lang="ts">
	import HtmlFrame from './HtmlFrame.svelte';
	import { linkSegments } from './text';
	import type { Scope } from './types';

	let {
		text,
		hasHtml = false,
		truncated = false,
		links = true,
		emailId = null,
		account = 'own',
		canChange = true
	}: { text: string | null; hasHtml?: boolean; truncated?: boolean; links?: boolean; emailId?: string | null; account?: Scope; canChange?: boolean } = $props();

	const canHtml = $derived(hasHtml && emailId !== null);
	// The HTML view is the default. The person can read the text part instead.
	let asText = $state(false);
	// The backend refused the HTML part, for example because it has too many levels.
	let noHtml = $state(false);

	const segments = $derived(linkSegments(text, links));
</script>

{#snippet link(label: string, href: string)}
	<!-- An outside link on a tap only. linkSegments() checked the address. resolve() is for app routes. -->
	<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
	<a {href} target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">{label}</a>
{/snippet}

{#if canHtml && text && !noHtml}
	<button class="mode" onclick={() => (asText = !asText)} aria-pressed={asText} title="Change between the HTML view and the text part.">{asText ? 'HTML' : 'Text'}</button>
{/if}
{#if canHtml && emailId && !noHtml && !(asText && text)}
	<HtmlFrame {emailId} {account} {canChange} onNoHtml={() => (noHtml = true)} />
{:else if text}
	<div class="body" data-mail-text>
		{#each segments as s, i (i)}{#if s.href}{@render link(s.text, s.href)}{:else}{s.text}{/if}{/each}
	</div>
	{#if truncated}<p class="muted small">Long message. The end is cut.</p>{/if}
{:else if hasHtml}
	<p class="muted small">HTML message. No text part.</p>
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
	.mode {
		margin-bottom: 8px;
	}
	.small {
		font-size: 0.9rem;
		margin: 8px 0 0;
	}
</style>
