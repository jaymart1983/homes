<!-- Links of one thread in the thread view (work package M9, design subsystem-mail.md 10.1, "Link to"):
     the linked listings, places and events, and a field that links the thread to a pasted Scout link.
     Each mail string and each label is text and never HTML. -->
<script lang="ts">
	import { errorText } from '../api';
	import { addLink, entityHref, getThreadLinks, removeLink, type MailLink } from './links';
	import { parseScoutRef } from './scoutref';
	import type { Scope } from './types';

	interface Props {
		account: Scope;
		threadId: string;
	}
	let { account, threadId }: Props = $props();

	const HELP = 'Paste a Scout link of a listing, a place or an event. Or type: listing 12.';

	let links = $state<MailLink[]>([]);
	let text = $state('');
	let error = $state('');
	let busy = $state(false);
	let open = $state(false);

	$effect(() => {
		const scope = account;
		const id = threadId;
		links = [];
		error = '';
		const ctrl = new AbortController();
		getThreadLinks(scope, id, ctrl.signal)
			.then((rows) => (links = rows))
			.catch(() => {});
		return () => ctrl.abort();
	});

	async function add(event: SubmitEvent) {
		event.preventDefault();
		const target = parseScoutRef(text);
		if (!target) {
			error = 'The text is not a Scout link.';
			return;
		}
		busy = true;
		error = '';
		try {
			const link = await addLink(account, threadId, target.type, target.id);
			links = [link, ...links.filter((l) => l.id !== link.id)];
			text = '';
			open = false;
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function remove(link: MailLink) {
		busy = true;
		error = '';
		try {
			await removeLink(link.id);
			links = links.filter((l) => l.id !== link.id);
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}
</script>

<section class="links" data-testid="thread-links" aria-label="Linked rows">
	{#each links as link (link.id)}
		<span class="chip">
			<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -- A fixed app path: /l/, /p/ or /e/ and a number. -->
			<a href={entityHref(link)}>{link.label || `${link.entity_type} ${link.entity_id}`}</a>
			<button class="x" aria-label="Remove link" title="Remove the link. The message stays." onclick={() => remove(link)} disabled={busy}>×</button>
		</span>
	{/each}
	{#if open}
		<form onsubmit={add}>
			<input type="text" bind:value={text} aria-label="Scout link" placeholder="Scout link" title={HELP} maxlength="300" autocomplete="off" />
			<button type="submit" disabled={busy || !text.trim()}>Link</button>
		</form>
	{:else}
		<button class="add" onclick={() => (open = true)} title={HELP}>Link to…</button>
	{/if}
	{#if error}<p class="error" role="alert">{error}</p>{/if}
</section>

<style>
	.links {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 8px;
		margin: 0 0 12px;
		font-size: 0.9rem;
	}
	.chip {
		display: inline-flex;
		align-items: center;
		border: 1px solid var(--border);
		border-radius: var(--radius);
		padding-left: 10px;
		min-height: var(--touch);
	}
	.chip a {
		color: var(--accent);
		overflow-wrap: anywhere;
	}
	.x {
		min-width: var(--touch);
		min-height: var(--touch);
		padding: 0;
		border: none;
		background: none;
		font-size: 1.3rem;
		color: var(--text-2);
	}
	form {
		display: flex;
		gap: 8px;
		flex: 1 1 240px;
	}
	input {
		flex: 1;
		min-width: 0;
		min-height: var(--touch);
	}
	button {
		min-height: var(--touch);
	}
	.error {
		flex-basis: 100%;
		margin: 0;
		color: var(--danger, #b00020);
	}
</style>
