<!-- Thread view (design subsystem-mail.md section 9.1): each message of one thread as text, with the actions
     archive, delete, Junk, Not junk, unread and flag. The shared alerts mailbox has no change control.
     Reply, reply all and forward open the compose screen (M7b). A draft opens in the compose screen.
     In Trash, "Delete forever" removes the messages. Attachments open with M6. -->
<script lang="ts">
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';
	import { errorText } from '../../../lib/api';
	import { destroyMessage, getThread, moveThread, setFlagged, setThreadSeen } from '../../../lib/mail/api';
	import AttachmentList from '../../../lib/mail/AttachmentList.svelte';
	import MessageFrame from '../../../lib/mail/MessageFrame.svelte';
	import ThreadLinks from '../../../lib/mail/ThreadLinks.svelte';
	import { addressText, fullDate, ID_RE, readView, senderText, sizeText, viewQuery } from '../../../lib/mail/text';
	import { composeQuery, type ComposeMode } from '../../../lib/mail/compose';
	import type { Message, MoveTarget, Thread } from '../../../lib/mail/types';

	const NOT_FOUND = 'The thread does not exist in this account.';

	const view = $derived(readView(page.url.searchParams));
	const threadId = $derived(page.params.thread ?? '');
	const query = $derived(viewQuery(view));

	let thread = $state<Thread | null>(null);
	let loadError = $state('');
	let actionError = $state('');
	let busy = $state(false);
	let run = 0;

	const messages = $derived(thread?.messages ?? []);
	const subject = $derived(messages[0]?.subject || '(no subject)');
	const canChange = $derived(thread !== null && !thread.read_only && view.account === 'own');
	const inJunk = $derived(messages.some((m) => m.mailbox_roles.includes('junk')));
	const allTrash = $derived(messages.length > 0 && messages.every((m) => m.mailbox_roles.includes('trash')));
	const allArchive = $derived(messages.length > 0 && messages.every((m) => m.mailbox_roles.includes('archive')));

	async function load(id: string, account: 'own' | 'alerts') {
		const mine = ++run;
		thread = null;
		loadError = '';
		actionError = '';
		// The app sends only an ID with the form of a JMAP ID.
		if (!ID_RE.test(id)) {
			loadError = NOT_FOUND;
			return;
		}
		try {
			const res = await getThread(account, id);
			if (mine !== run) return;
			thread = res;
			// A GET request changes no data. The view sets the read mark with a separate change request.
			if (!res.read_only && account === 'own' && res.messages.some((m) => m.unread)) {
				setThreadSeen(id, true).catch(() => {});
			}
		} catch (err) {
			if (mine !== run) return;
			loadError = errorText(err);
		}
	}

	$effect(() => {
		load(threadId, view.account);
		return () => {
			run++;
		};
	});

	async function act(fn: () => Promise<unknown>, leave: boolean) {
		if (busy) return;
		busy = true;
		actionError = '';
		try {
			await fn();
			// The path comes from resolve(). The query names the folder to go back to.
			// eslint-disable-next-line svelte/no-navigation-without-resolve
			if (leave) await goto(`${resolve('/mail')}${query}`);
		} catch (err) {
			actionError = errorText(err);
		} finally {
			busy = false;
		}
	}

	// From a folder, only the messages in that folder move. From the Inbox or a search, the thread moves.
	const move = (to: MoveTarget) => act(() => moveThread(threadId, to, view.box), true);
	const unread = () => act(() => setThreadSeen(threadId, false), true);

	// Only a message that is in Trash and in no other folder can be removed for all time.
	const onlyTrash = (m: Message) => m.mailbox_roles.length === 1 && m.mailbox_roles[0] === 'trash' && m.mailbox_ids.length === 1;

	function destroy() {
		const ids = messages.filter(onlyTrash).map((m) => m.id);
		if (!ids.length || !window.confirm(ids.length === 1 ? 'Delete this message forever?' : `Delete these ${ids.length} messages forever?`)) return;
		act(async () => {
			for (const id of ids) {
				await destroyMessage(id);
				// A failure of a later message leaves the view correct.
				if (thread) thread.messages = thread.messages.filter((m) => m.id !== id);
			}
		}, true);
	}

	const isDraft = (m: Message) => m.mailbox_roles.includes('drafts');

	/** Open the compose screen for a reply, a forward or a saved draft. The query keeps the view to go back to. */
	function compose(m: Message, mode: ComposeMode | 'draft') {
		const values: Record<string, string> = mode === 'draft' ? { draft: m.id } : { thread: threadId, msg: m.id, mode };
		// The path comes from resolve().
		// eslint-disable-next-line svelte/no-navigation-without-resolve
		goto(`${resolve('/mail/compose')}${composeQuery(view, values)}`);
	}

	function flag(emailId: string, flagged: boolean) {
		act(async () => {
			await setFlagged(emailId, flagged);
			const m = thread?.messages.find((x) => x.id === emailId);
			if (m) m.flagged = flagged;
		}, false);
	}
</script>

<svelte:head><title>Mail · Scout Guide</title></svelte:head>

<main class="page thread">
	<div class="bar">
		<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
		<a class="btn" href={`${resolve('/mail')}${query}`} aria-label="Back">‹ Back</a>
		{#if canChange}
			<div class="actions">
				{#if !allArchive && !inJunk}<button onclick={() => move('archive')} disabled={busy}>Archive</button>{/if}
				{#if !allTrash}
					<button onclick={() => move('trash')} disabled={busy} title="Move to Trash">Delete</button>
				{:else if messages.some(onlyTrash)}
					<button class="danger" onclick={destroy} disabled={busy} title="Remove from Trash. You cannot get the message back.">Delete forever</button>
				{/if}
				{#if inJunk}
					<button onclick={() => move('inbox')} disabled={busy} title="Move to the Inbox. The spam filter learns from this.">Not junk</button>
				{:else}
					<button onclick={() => move('junk')} disabled={busy} title="Move to Junk. The spam filter learns from this.">Junk</button>
				{/if}
				<button onclick={unread} disabled={busy} title="Mark as unread">Unread</button>
			</div>
		{/if}
	</div>
	{#if loadError}
		<p class="error" role="alert">{loadError}</p>
	{:else if !thread}
		<p class="muted">Loading…</p>
	{:else}
		<h1>{subject}</h1>
		{#if thread.read_only}<p class="tag" title="Both persons can read this mailbox. No person can change it.">Read-only</p>{/if}
		{#if actionError}<p class="error" role="alert">{actionError}</p>{/if}
		<!-- M9: the listings, places and events that are linked to this thread. -->
		<ThreadLinks account={view.account} {threadId} />
		{#each messages as m (m.id)}
			<article class="card" aria-label={`Message from ${senderText(m.from)}`}>
				<header>
					<div class="who">
						<strong>{senderText(m.from)}</strong>
						{#if m.from[0]?.name && m.from[0]?.email}<span class="muted mono">{m.from[0].email}</span>{/if}
						<span class="muted">{fullDate(m.received_at || m.sent_at)}</span>
						{#if m.to.length}<span class="muted">To: {addressText(m.to)}</span>{/if}
						{#if m.cc.length}<span class="muted">Cc: {addressText(m.cc)}</span>{/if}
						{#if m.subject && m.subject !== subject}<span>{m.subject}</span>{/if}
					</div>
					{#if canChange}
						<button class="flag" class:on={m.flagged} aria-label="Flag" aria-pressed={m.flagged} title="Flag" onclick={() => flag(m.id, !m.flagged)} disabled={busy}>{m.flagged ? '★' : '☆'}</button>
					{/if}
				</header>
				<MessageFrame text={m.body_text} hasHtml={m.has_html} truncated={m.body_truncated} links={!m.mailbox_roles.includes('junk')} emailId={ID_RE.test(m.id) ? m.id : null} account={view.account} {canChange} />
				{#if m.attachments.length}
					<AttachmentList emailId={m.id} account={view.account} attachments={m.attachments} />
				{/if}
				<!-- A Junk message and a Trash message get no reply control. Move the message first. -->
				{#if ID_RE.test(m.id) && !m.mailbox_roles.includes('junk') && !m.mailbox_roles.includes('trash')}
					<div class="reply">
						{#if isDraft(m)}
							{#if canChange}<button onclick={() => compose(m, 'draft')}>Edit draft</button>{/if}
						{:else}
							<button onclick={() => compose(m, 'reply')}>Reply</button>
							{#if m.to.length + m.cc.length > 1}<button onclick={() => compose(m, 'all')}>Reply all</button>{/if}
							<button onclick={() => compose(m, 'forward')}>Forward</button>
						{/if}
					</div>
				{/if}
			</article>
		{/each}
	{/if}
</main>

<style>
	.bar {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
		align-items: center;
		justify-content: space-between;
		margin-bottom: 12px;
	}
	.actions {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
	}
	.btn {
		display: inline-flex;
		align-items: center;
		min-height: var(--touch);
		min-width: var(--touch);
		padding: 0 12px;
		border-radius: var(--radius);
		border: 1px solid var(--border);
		background: var(--surface);
		color: var(--text);
		text-decoration: none;
	}
	h1 {
		font-size: 1.3rem;
		overflow-wrap: anywhere;
	}
	.tag {
		display: inline-block;
		margin: 0 0 12px;
		padding: 2px 8px;
		border-radius: 12px;
		background: var(--surface-2);
		color: var(--text-2);
		font-size: 0.8rem;
	}
	header {
		display: flex;
		gap: 8px;
		align-items: flex-start;
		margin-bottom: 12px;
	}
	.who {
		flex: 1;
		min-width: 0;
		display: flex;
		flex-direction: column;
		gap: 2px;
		font-size: 0.9rem;
		overflow-wrap: anywhere;
	}
	.who strong {
		font-size: 1rem;
	}
	.flag {
		flex: none;
		min-width: var(--touch);
		padding: 0;
		font-size: 1.2rem;
	}
	.flag.on {
		color: var(--favorite);
	}
	.danger {
		color: var(--danger);
	}
	.reply {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
		margin-top: 12px;
	}
</style>
