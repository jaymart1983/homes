<!-- One AiR thread (AIR-PLAN 3.2 and 3.5). Owner: stream S3 (AiR).
	fileId: the thread of this File. No fileId: the main thread of the user.
	compact: the small form inside a File. -->
<script lang="ts">
	import { onDestroy, onMount, tick } from 'svelte';
	import { errorText } from '../api';
	import { filesStore } from '../files/files.svelte';
	import { mapCommands, mapScope } from '../scope/scope.svelte';
	import RichText from '../text/RichText.svelte';
	import { cancelRun, clearThread, connect, loadThread, sendMessage } from './air';
	import {
		addDelta,
		align,
		capReachedText,
		chipRefs,
		effectiveMode,
		pollAfter,
		newClientId,
		newStream,
		nextMode,
		progressText,
		runActive,
		scopeLabel,
		shownBody,
		spendLine,
		textRefs,
		upsert,
		type ScopeMode,
		type StreamBuf
	} from './stream';
	import type { AirRef, Msg, Run, Spend, Thread } from './types';

	interface Props {
		fileId?: number;
		compact?: boolean;
	}
	let { fileId, compact = false }: Props = $props();

	const MAX_TEXT = 4000;

	let thread = $state<Thread | null>(null);
	let messages = $state<Msg[]>([]);
	let runs = $state<Run[]>([]);
	let spend = $state<Spend | null>(null);
	let streams = $state<Record<number, StreamBuf>>({});
	let text = $state('');
	let sending = $state(false);
	let error = $state('');
	let capHit = $state(false);
	let newFile = $state<{ id: number; title: string } | null>(null);
	let override = $state<ScopeMode | null>(null);
	let list: HTMLDivElement | undefined = $state();
	let close: (() => void) | null = null;

	let hasArea = $derived(mapScope.current.saved_area_id !== null);
	let mode = $derived(effectiveMode(mapScope.current.mode, override, hasArea));
	let label = $derived(scopeLabel(mode, mapScope.current.saved_area_name));
	let paused = $derived(capHit || (spend?.paused ?? false));

	async function scrollEnd(): Promise<void> {
		await tick();
		if (list) list.scrollTop = list.scrollHeight;
	}

	function putMessage(m: Msg): void {
		messages = upsert(messages, m);
		if (m.state !== 'streaming' && streams[m.id]) {
			const next = { ...streams };
			delete next[m.id];
			streams = next;
		} else if (m.state === 'streaming' && !streams[m.id] && m.body) {
			streams = { ...streams, [m.id]: align(newStream(), m.body, 0) };
		}
		if (m.state === 'cap_reached') capHit = true;
		void scrollEnd();
	}

	async function load(): Promise<void> {
		try {
			const view = await loadThread(fileId);
			thread = view.thread;
			messages = [];
			for (const m of view.messages) messages = upsert(messages, m);
			runs = view.runs;
			spend = view.spend;
			error = '';
			close?.();
			close = connect(view.thread.id, {
				delta(replyId, seq, piece) {
					streams = { ...streams, [replyId]: addDelta(streams[replyId] ?? newStream(), seq, piece) };
					void scrollEnd();
				},
				message: putMessage,
				run(r) {
					runs = upsert(runs, r);
				},
				file(id, title) {
					filesStore.refresh();
					newFile = { id, title };
				},
				spend(s) {
					spend = s;
					if (!s.paused) capHit = false;
				},
				lastId: () => pollAfter(messages)
			});
			void scrollEnd();
		} catch (err) {
			error = errorText(err);
		}
	}

	onMount(load);
	onDestroy(() => close?.());

	async function send(): Promise<void> {
		const body = text.trim();
		if (!body || !thread || sending) return;
		sending = true;
		error = '';
		const scope = { ...mapScope.snapshot(), mode };
		try {
			const res = await sendMessage(thread.id, body.slice(0, MAX_TEXT), scope, newClientId());
			if (res.ok) {
				putMessage(res.message);
				text = '';
			} else {
				capHit = true;
				if (res.spend) spend = res.spend;
				if (res.message) putMessage(res.message);
				text = '';
			}
		} catch (err) {
			error = errorText(err);
		} finally {
			sending = false;
		}
	}

	function onKey(e: KeyboardEvent): void {
		if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
			e.preventDefault();
			void send();
		}
	}

	async function clear(): Promise<void> {
		if (!thread) return;
		try {
			await clearThread(thread.id);
			await load();
		} catch (err) {
			error = errorText(err);
		}
	}

	async function cancel(run: Run): Promise<void> {
		try {
			runs = upsert(runs, await cancelRun(run.id));
		} catch (err) {
			error = errorText(err);
		}
	}

	function tapScope(): void {
		override = nextMode(mode, hasArea);
	}

	function openRef(ref: AirRef): void {
		if (ref.type === 'listing') mapCommands.selectListing(ref.id);
		else if (ref.type === 'file') filesStore.open(ref.id);
	}

	function openNewFile(): void {
		if (!newFile) return;
		filesStore.open(newFile.id);
		newFile = null;
	}
</script>

<section class="air-thread" class:compact data-testid="air-thread" data-file-id={fileId ?? ''}>
	<header class="bar">
		<span class="title">{fileId ? 'AiR on this File' : 'AiR'}</span>
		{#if spend}
			<span class="spend" data-testid="air-spend" title="AI cost this month">{spendLine(spend)}</span>
		{/if}
		<button class="ghost" onclick={clear} title="Start a new context. The history stays." disabled={!thread}>Clear</button>
	</header>

	<div class="list" bind:this={list}>
		{#each messages as m (m.id)}
			<div class="msg {m.role}" data-testid="air-msg" data-role={m.role} data-state={m.state}>
				{#if m.role === 'user'}
					<p class="plain">{m.body}</p>
				{:else}
					{@const body = shownBody(m, streams[m.id])}
					{#if body}
						<RichText text={body} refs={textRefs(m.refs)} />
					{:else if m.state === 'streaming'}
						<p class="muted">…</p>
					{/if}
					{#if m.state === 'failed'}<p class="muted">Failed</p>{/if}
				{/if}
				{#if chipRefs(m.refs).length}
					<div class="chips">
						{#each chipRefs(m.refs) as r (r.type + r.id)}
							{#if r.type === 'file'}
								<button class="chip" data-testid="air-file-chip" onclick={() => openRef(r)} title="Open the File">📄 {r.label ?? `File ${r.id}`}</button>
							{:else if r.type === 'listing'}
								<button class="chip" data-testid="air-listing-chip" onclick={() => openRef(r)} title="Show on the map">🏠 {r.label ?? `Listing ${r.id}`}</button>
							{:else}
								<span class="chip">Run {r.id}</span>
							{/if}
						{/each}
					</div>
				{/if}
			</div>
		{/each}

		{#each runs as r (r.id)}
			<div class="run" data-testid="air-run" data-state={r.state} title={r.task}>
				<div class="run-head">
					<span class="kind">{r.kind.replace('_', ' ')}</span>
					<span class="state">{r.state.replace('_', ' ')}</span>
				</div>
				<div class="meter"><span style:width={`${r.progress.total ? Math.min(100, (100 * r.progress.done) / r.progress.total) : 0}%`}></span></div>
				<div class="run-foot">
					<span>{progressText(r)}</span>
					<span title="Cost so far">${(r.spent_usd ?? 0).toFixed(2)}</span>
					{#if r.file_id}
						<button class="chip" data-testid="air-file-chip" onclick={() => filesStore.open(r.file_id!)}>📄 File</button>
					{/if}
					{#if runActive(r)}
						<button class="ghost" data-testid="air-run-cancel" onclick={() => cancel(r)}>Cancel</button>
					{/if}
				</div>
			</div>
		{/each}
	</div>

	{#if newFile}
		<div class="notice">
			<button class="chip" data-testid="air-file-chip" onclick={openNewFile}>📄 {newFile.title || 'New File'}</button>
			<button class="ghost" onclick={() => (newFile = null)} title="Dismiss">✕</button>
		</div>
	{/if}

	{#if paused && spend}
		<p class="cap" data-testid="air-cap">{capReachedText(spend)}</p>
	{/if}
	{#if error}<p class="error">{error}</p>{/if}

	<div class="composer">
		<button class="scope" data-testid="air-scope" onclick={tapScope} title="What AiR looks at. Tap to change.">{label}</button>
		<div class="row">
			<textarea
				data-testid="air-input"
				bind:value={text}
				onkeydown={onKey}
				maxlength={MAX_TEXT}
				rows={compact ? 1 : 2}
				placeholder="Ask AiR"
				aria-label="Message to AiR"
			></textarea>
			<button class="primary" data-testid="air-send" onclick={send} disabled={sending || !text.trim() || !thread}>Send</button>
		</div>
	</div>
</section>

<style>
	.air-thread {
		display: flex;
		flex-direction: column;
		height: 100%;
		min-height: 0;
		background: var(--surface);
		color: var(--text);
	}
	.air-thread.compact {
		max-height: 420px;
	}
	.bar {
		display: flex;
		align-items: center;
		gap: 8px;
		padding: 8px 10px;
		border-bottom: 1px solid var(--border);
	}
	.title {
		font-weight: 600;
		flex: 1;
	}
	.spend {
		font-size: 0.8rem;
		color: var(--text-2);
	}
	.list {
		flex: 1;
		min-height: 0;
		overflow-y: auto;
		padding: 8px 10px;
		display: flex;
		flex-direction: column;
		gap: 8px;
	}
	.msg {
		max-width: 92%;
		padding: 6px 10px;
		border-radius: var(--radius, 10px);
		background: var(--surface-2);
		overflow-wrap: anywhere;
	}
	.msg.user {
		align-self: flex-end;
		background: var(--accent);
		color: var(--accent-text);
	}
	.msg.event {
		align-self: center;
		font-size: 0.85rem;
		background: transparent;
		border: 1px dashed var(--border);
	}
	.plain {
		margin: 0;
		white-space: pre-wrap;
	}
	.muted {
		margin: 0;
		color: var(--text-2);
	}
	.chips {
		display: flex;
		flex-wrap: wrap;
		gap: 6px;
		margin-top: 6px;
	}
	.chip {
		font-size: 0.82rem;
		border: 1px solid var(--accent);
		border-radius: 999px;
		padding: 2px 10px;
		background: var(--surface-2);
		color: var(--text);
		cursor: pointer;
	}
	.run {
		border: 1px solid var(--border);
		border-radius: var(--radius, 10px);
		padding: 8px;
		font-size: 0.85rem;
	}
	.run-head,
	.run-foot {
		display: flex;
		gap: 8px;
		align-items: center;
		justify-content: space-between;
	}
	.kind {
		text-transform: capitalize;
		font-weight: 600;
	}
	.state {
		color: var(--text-2);
	}
	.meter {
		height: 4px;
		background: var(--surface-2);
		border-radius: 2px;
		margin: 6px 0;
		overflow: hidden;
	}
	.meter span {
		display: block;
		height: 100%;
		background: var(--accent);
	}
	.notice {
		display: flex;
		gap: 6px;
		align-items: center;
		padding: 4px 10px;
	}
	.cap {
		margin: 0;
		padding: 6px 10px;
		background: var(--warn-bg);
		color: var(--warn-text);
		font-size: 0.85rem;
	}
	.error {
		margin: 0;
		padding: 4px 10px;
		color: var(--danger);
		font-size: 0.85rem;
	}
	.composer {
		border-top: 1px solid var(--border);
		padding: 8px 10px calc(8px + var(--safe-bottom, 0px));
		display: flex;
		flex-direction: column;
		gap: 6px;
	}
	.scope {
		align-self: flex-start;
		font-size: 0.78rem;
		border: 1px solid var(--border);
		border-radius: 999px;
		padding: 2px 10px;
		background: var(--surface-2);
		color: var(--text);
		cursor: pointer;
	}
	.row {
		display: flex;
		gap: 6px;
		align-items: flex-end;
	}
	textarea {
		flex: 1;
		resize: none;
		min-width: 0;
		font: inherit;
	}
	.ghost {
		background: transparent;
		border: none;
		color: var(--text-2);
		cursor: pointer;
	}
</style>
