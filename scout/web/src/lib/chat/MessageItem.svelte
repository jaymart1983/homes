<!--
	One message of a thread (subsystem-shared-chat.md 7.2).
	- A person message shows the author name and a color for each person. An AI message shows "Scout" and the model.
	- Kinds: text, proposal (a card), job_status (a live card), job_result and system.
	- Actions: Pin (also a long press), Edit and Hide on an own message.
	Message text is data. RichText draws it as text tokens.
-->
<script lang="ts">
	import { resolve } from '$app/paths';
	import JobCardView from './JobCard.svelte';
	import ProposalCard from './ProposalCard.svelte';
	import RefChip from './RefChip.svelte';
	import RichText from './RichText.svelte';
	import type { JobCard, Message } from './types';

	interface Props {
		message: Message;
		viewerId: number;
		/** The text of a reply in progress, from the chat.delta events. Null: use the message text. */
		liveBody?: string | null;
		seen?: string[];
		slugs?: Record<string, string>;
		jobCard?: JobCard | null;
		busy?: boolean;
		readOnly?: boolean;
		onpin: (m: Message) => void;
		onedit: (m: Message, body: string) => Promise<boolean>;
		onhide: (m: Message) => void;
		oncard: (m: Message, button: string) => void;
		onjob: (m: Message, button: 'cancel' | 'retry') => void;
	}
	let { message, viewerId, liveBody = null, seen = [], slugs = {}, jobCard = null, busy = false, readOnly = false, onpin, onedit, onhide, oncard, onjob }: Props = $props();

	const LONG_PRESS_MS = 550;

	let editing = $state(false);
	let draft = $state('');
	let saving = $state(false);
	let pressTimer: ReturnType<typeof setTimeout> | null = null;

	let body = $derived(liveBody ?? message.body);
	let streaming = $derived(message.state === 'streaming');
	let side = $derived(message.author_kind === 'ai' ? 'ai' : message.author_kind === 'system' ? 'system' : message.author_user_id === viewerId ? 'mine' : 'theirs');
	let pinnable = $derived(
		!message.hidden && ['text', 'job_result', 'system'].includes(message.kind) && (message.state === 'done' || message.state === 'stopped') && !!message.body.trim()
	);
	let time = $derived(new Date(message.created_at).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }));
	// The result message of a cloud job. Code on the server writes its first words (scout.core.chat.cloud_jobs).
	let resultListing = $derived(message.kind === 'job_result' && message.body.startsWith('House research') ? message.refs.find((r) => r.entity_type === 'listing') : undefined);
	let scanResult = $derived(message.kind === 'job_result' && message.body.startsWith('Scan done'));

	function startEdit() {
		draft = message.body;
		editing = true;
	}

	async function save() {
		const text = draft.trim();
		if (!text || saving) return;
		saving = true;
		const ok = await onedit(message, text);
		saving = false;
		if (ok) editing = false;
	}

	function pressStart(e: PointerEvent) {
		if (!pinnable || e.pointerType === 'mouse' || editing) return;
		pressTimer = setTimeout(() => {
			pressTimer = null;
			onpin(message);
		}, LONG_PRESS_MS);
	}

	function pressEnd() {
		if (pressTimer) clearTimeout(pressTimer);
		pressTimer = null;
	}
</script>

<li class={`msg ${side}`} data-testid="message" data-message-id={message.message_id} data-kind={message.kind} data-state={message.state}>
	{#if message.kind === 'system'}
		<p class="system" data-testid="system-message">{message.hidden ? 'Hidden' : message.body}</p>
	{:else}
		<div class="head">
			<span class="author" data-testid="author">{message.author}</span>
			{#if message.author_kind === 'ai' && message.model}<span class="model" data-testid="model">{message.model}</span>{/if}
			<time datetime={message.created_at}>{time}</time>
			{#if message.edited_at && !message.hidden}<span class="mark">edited</span>{/if}
			{#if message.state === 'stopped' && message.kind === 'text'}<span class="mark" data-testid="stopped-mark">stopped</span>{/if}
			{#if message.state === 'failed' && message.kind === 'text'}<span class="mark failed">failed</span>{/if}
			{#if message.asks_ai && message.author_kind === 'person'}<span class="mark">asked Scout</span>{/if}
		</div>
		<!-- A long press opens the pin sheet on a phone. The Pin button does the same for a keyboard and a mouse. -->
		<div class="bubble" role="group" aria-label={`Message of ${message.author}`} onpointerdown={pressStart} onpointerup={pressEnd} onpointercancel={pressEnd} onpointermove={pressEnd}>
			{#if message.hidden}
				<p class="muted hidden">Hidden</p>
			{:else if editing}
				<textarea bind:value={draft} rows="3" maxlength="8000" aria-label="Message text" data-testid="edit-text"></textarea>
				<div class="row">
					<button class="primary" onclick={save} disabled={saving || !draft.trim()} data-testid="edit-save">Save</button>
					<button onclick={() => (editing = false)} disabled={saving}>Cancel</button>
				</div>
			{:else if message.kind === 'proposal'}
				<ProposalCard {message} {busy} ontap={(b) => oncard(message, b)} />
			{:else if message.kind === 'job_status'}
				<JobCardView {message} card={jobCard} {busy} ontap={(b) => onjob(message, b)} />
			{:else}
				{#if streaming && !body}
					<p class="thinking" data-testid="thinking">Scout is thinking…</p>
				{:else}
					<div data-testid="body"><RichText text={body} refs={message.refs} {slugs} /></div>
				{/if}
				{#if resultListing}
					<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
					<a class="open" href={`/?listing=${resultListing.entity_id}&tab=research`} data-testid="open-report">Open report</a>
				{:else if scanResult}
					<a class="open" href={resolve('/feed/candidates')} data-testid="open-candidates">Open candidates</a>
				{/if}
			{/if}
			{#if !message.hidden && message.refs.length && !editing}
				<ul class="chips" aria-label="Records">
					{#each message.refs as ref (`${ref.entity_type}:${ref.entity_id}`)}
						<li><RefChip type={ref.entity_type} id={ref.entity_id} name={ref.name} slug={slugs[`${ref.entity_type}:${ref.entity_id}`] ?? null} /></li>
					{/each}
				</ul>
			{/if}
		</div>
		{#if !editing && !message.hidden && (pinnable || (message.can_edit && !readOnly))}
			<div class="actions">
				{#if pinnable}<button class="link" onclick={() => onpin(message)} data-testid="pin">Pin</button>{/if}
				{#if message.can_edit && !readOnly}
					<button class="link" onclick={startEdit} data-testid="edit">Edit</button>
					<button class="link" onclick={() => onhide(message)} data-testid="hide">Hide</button>
				{/if}
			</div>
		{/if}
	{/if}
	{#if seen.length}<p class="seen" data-testid="seen-by">Seen by {seen.join(', ')}</p>{/if}
</li>

<style>
	.msg {
		list-style: none;
		display: flex;
		flex-direction: column;
		align-items: flex-start;
		margin: 0 0 12px;
		min-width: 0;
	}
	.msg.mine {
		align-items: flex-end;
	}
	.msg.system {
		align-items: center;
	}
	.head {
		display: flex;
		flex-wrap: wrap;
		align-items: baseline;
		gap: 6px;
		font-size: 0.8rem;
		color: var(--text-2);
		margin-bottom: 2px;
		max-width: 100%;
	}
	.author {
		font-weight: 600;
		color: var(--chat-person, var(--text));
	}
	.mine .author {
		color: var(--accent);
	}
	.theirs .author {
		color: #8a3b9c;
	}
	.ai .author {
		color: #b45309;
	}
	:global(:root[data-theme='dark']) .theirs .author {
		color: #d6a2e2;
	}
	:global(:root[data-theme='dark']) .ai .author {
		color: #f5b461;
	}
	.model,
	.mark {
		font-size: 0.75rem;
		border: 1px solid var(--border);
		border-radius: 999px;
		padding: 0 6px;
	}
	.mark.failed {
		color: var(--danger);
		border-color: var(--danger);
	}
	.bubble {
		max-width: min(100%, 620px);
		min-width: 0;
		background: var(--surface);
		border: 1px solid var(--border);
		border-radius: var(--radius);
		padding: 8px 12px;
		-webkit-touch-callout: none;
	}
	.mine .bubble {
		background: color-mix(in srgb, var(--accent) 12%, var(--surface));
	}
	.theirs .bubble {
		border-left: 3px solid #8a3b9c;
	}
	.ai .bubble {
		border-left: 3px solid #b45309;
	}
	.system {
		font-size: 0.85rem;
		color: var(--text-2);
		margin: 0;
		text-align: center;
		overflow-wrap: anywhere;
	}
	.thinking,
	.hidden {
		margin: 0;
		color: var(--text-2);
		font-style: italic;
	}
	textarea {
		width: 100%;
		min-width: min(70vw, 420px);
		border: 1px solid var(--border);
		border-radius: var(--radius);
		padding: 8px;
		background: var(--surface);
	}
	.row {
		display: flex;
		gap: 8px;
		margin-top: 6px;
	}
	.chips {
		list-style: none;
		display: flex;
		flex-wrap: wrap;
		gap: 6px;
		padding: 0;
		margin: 8px 0 0;
	}
	.chips li {
		min-width: 0;
		max-width: 100%;
	}
	.open {
		display: inline-flex;
		align-items: center;
		min-height: var(--touch);
		margin-top: 6px;
		color: var(--accent);
		font-weight: 600;
	}
	.actions {
		display: flex;
		gap: 4px;
	}
	button.link {
		border: none;
		background: none;
		color: var(--text-2);
		padding: 0 8px;
		min-height: 32px;
		font-size: 0.8rem;
	}
	.seen {
		font-size: 0.75rem;
		color: var(--text-2);
		margin: 2px 0 0;
		align-self: flex-end;
	}
</style>
