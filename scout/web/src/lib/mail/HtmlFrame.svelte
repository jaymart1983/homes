<!-- The HTML body of one message in a sandboxed frame (design subsystem-mail.md sections 9.3 and 11, M6).

     Rules:
     - The frame has no script permission, no form permission, no top navigation and an opaque origin.
     - Remote images are hidden until the person asks for them. They then load from the image proxy only.
     - The page cannot read the frame, so the frame has a fixed height and its own scroll.
     - The backend removes each link address from a Junk message.
     - When the backend has no safe HTML for the message (404), the component calls onNoHtml. -->
<script lang="ts">
	import { ApiError, errorText } from '../api';
	import { getMessageHtml, setImagesAlways, type MessageHtml } from './htmlApi';
	import { FRAME_SANDBOX, checkedProxy, frameDocument } from './purify';
	import type { Scope } from './types';

	let { emailId, account, canChange = true, onNoHtml }: { emailId: string; account: Scope; canChange?: boolean; onNoHtml?: () => void } = $props();

	let data = $state<MessageHtml | null>(null);
	let error = $state('');
	let tall = $state(false);
	let busy = $state(false);
	let run = 0;

	const doc = $derived(data ? frameDocument(data.html, data.css, data.images.shown ? checkedProxy(data.images.proxy_origin) : null) : '');

	async function load(images: boolean) {
		const mine = ++run;
		error = '';
		try {
			const res = await getMessageHtml(account, emailId, images);
			if (mine === run) data = res;
		} catch (err) {
			if (mine !== run) return;
			error = errorText(err);
			if (err instanceof ApiError && err.status === 404) onNoHtml?.();
		}
	}

	$effect(() => {
		data = null;
		load(false);
		return () => {
			run++;
		};
	});

	async function always(allow: boolean) {
		if (busy) return;
		busy = true;
		try {
			await setImagesAlways(account, emailId, allow);
			await load(allow);
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}
</script>

{#if error}<p class="error" role="alert">{error}</p>{/if}
{#if data}
	{#if data.images.can_show && (data.images.blocked > 0 || data.images.shown)}
		<div class="bar" data-mail-images>
			{#if data.images.shown}
				{#if data.images.always && canChange}
					<button onclick={() => always(false)} disabled={busy} title="Hide images in later messages of this sender.">Stop for this sender</button>
				{/if}
			{:else}
				<span class="muted" title="Remote images can tell the sender that you opened the message. Scout loads them through its image proxy only after you ask.">Images are hidden.</span>
				<button onclick={() => load(true)} disabled={busy}>Show images</button>
				{#if canChange}
					<button onclick={() => always(true)} disabled={busy} title="Show images in each message of this sender.">Always for this sender</button>
				{/if}
			{/if}
		</div>
	{/if}
	<iframe class:tall title="Message" sandbox={FRAME_SANDBOX} referrerpolicy="no-referrer" srcdoc={doc} data-mail-frame></iframe>
	<div class="bar">
		<button onclick={() => (tall = !tall)} aria-pressed={tall} title="Change the height of the message view.">{tall ? 'Shorter' : 'Taller'}</button>
		{#if data.truncated}<span class="muted">Long message. The end is cut.</span>{/if}
	</div>
{:else if !error}
	<p class="muted">Loading…</p>
{/if}

<style>
	iframe {
		display: block;
		width: 100%;
		height: min(70vh, 640px);
		border: 1px solid var(--border);
		border-radius: var(--radius);
		background: #fff;
	}
	iframe.tall {
		height: 200vh;
	}
	.bar {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
		align-items: center;
		margin: 8px 0;
		font-size: 0.9rem;
	}
</style>
