<!-- The attachments of one message (design subsystem-mail.md section 9.4, M6).
     Each file opens from the second origin content.scoutguide.net with a short-lived link.
     A file name is text. Only PDF and raster images have the Open button. Each other type is a download. -->
<script lang="ts">
	import { errorText } from '../api';
	import { getAttachmentLink, PREVIEW_TYPES } from './htmlApi';
	import { sizeText } from './text';
	import type { Attachment, Scope } from './types';

	let { emailId, account, attachments }: { emailId: string; account: Scope; attachments: Attachment[] } = $props();

	let error = $state('');
	let busy = $state(false);

	// Only a URL of the content origin opens. The origin is never the app origin.
	function safeUrl(url: string): string | null {
		try {
			const u = new URL(url);
			return u.protocol === 'https:' && u.origin !== location.origin && u.pathname.startsWith('/content/') ? u.toString() : null;
		} catch {
			return null;
		}
	}

	async function open(a: Attachment, inline: boolean) {
		if (busy || !a.part_id) return;
		busy = true;
		error = '';
		// Open the tab in the tap, before the request. A browser blocks a tab that opens later.
		const tab = inline ? window.open('about:blank', '_blank') : null;
		if (tab) tab.opener = null;
		try {
			const link = await getAttachmentLink(account, emailId, a.part_id, inline);
			const url = safeUrl(link.url);
			if (!url) throw new Error('The file link is not valid.');
			if (tab) tab.location.replace(url);
			else window.location.assign(url);
		} catch (err) {
			tab?.close();
			error = errorText(err);
		} finally {
			busy = false;
		}
	}
</script>

<ul class="files" aria-label="Attachments">
	{#each attachments as a, i (i)}
		<li>
			<span class="name"><span class="mono">{a.name || '(no name)'}</span> <span class="muted">{sizeText(a.size)}</span></span>
			{#if a.part_id}
				{#if a.type && PREVIEW_TYPES.has(a.type)}
					<button onclick={() => open(a, true)} disabled={busy} title="Open in a new tab.">Open</button>
				{/if}
				<button onclick={() => open(a, false)} disabled={busy}>Download</button>
			{/if}
		</li>
	{/each}
</ul>
{#if error}<p class="error" role="alert">{error}</p>{/if}

<style>
	.files {
		list-style: none;
		margin: 12px 0 0;
		padding: 8px 0 0;
		border-top: 1px solid var(--border);
		font-size: 0.9rem;
	}
	li {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
		align-items: center;
		margin-bottom: 6px;
	}
	.name {
		flex: 1;
		min-width: 0;
		overflow-wrap: anywhere;
	}
</style>
