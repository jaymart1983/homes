<!-- One File over the Files drawer, full screen height, with a back button (AIR-PLAN S4).
	The title, the text and "My notes" save automatically (800 ms after the last change).
	A change of the other person during the edit gives HTTP 409. The view then loads the server text. -->
<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import AirThread from '../air/AirThread.svelte';
	import { ApiError, errorText } from '../api';
	import { mapCommands } from '../scope/scope.svelte';
	import { session } from '../session.svelte';
	import RichText from '../text/RichText.svelte';
	import {
		addComment,
		ConflictError,
		deleteFile,
		finishReview,
		getFile,
		getFileLive,
		KIND_LABEL,
		listUsers,
		MAX_TITLE,
		patchFile,
		putNote,
		requestReview,
		type FileComment,
		type FileRef,
		type FileRun,
		type FileDoc,
		type FileNote,
		type Person,
		type Review
	} from './api';
	import { Autosaver, type SaveState } from './autosave';
	import { filesStore } from './files.svelte';

	let { id }: { id: number } = $props();

	let doc = $state<FileDoc | null>(null);
	let notes = $state<FileNote[]>([]);
	let review = $state<Review | null>(null);
	let comments = $state<FileComment[]>([]);
	let people = $state<Person[]>([]);
	let loadError = $state('');
	let error = $state('');
	let title = $state('');
	let body = $state('');
	let myNote = $state('');
	let editing = $state(false);
	let fileState = $state<SaveState>('saved');
	let noteState = $state<SaveState>('saved');
	let notice = $state('');
	let reviewer = $state<number | null>(null);
	let reviewNote = $state('');
	let flagging = $state(false);
	let commentText = $state('');
	let busy = $state(false);
	let airOpen = $state(false);
	let refs = $state<FileRef[]>([]);
	let liveRun = $state<FileRun | null>(null);
	let pollTimer: ReturnType<typeof setTimeout> | null = null;
	let gone = false;
	const POLL_MS = 4000;
	let version = 1;

	let me = $derived(session.user?.id ?? 0);
	let others = $derived(people.filter((p) => p.id !== me));
	let otherNotes = $derived(notes.filter((n) => n.author_user_id !== me && n.body.trim()));
	let saveText = $derived(
		[fileState, noteState].includes('error')
			? 'Not saved'
			: [fileState, noteState].some((s) => s === 'saving' || s === 'pending')
				? 'Saving…'
				: 'Saved'
	);

	function nameOf(userId: number): string {
		return people.find((p) => p.id === userId)?.display_name ?? `User ${userId}`;
	}

	const fileSaver = new Autosaver<{ title: string; body_md: string }>({
		save: async (value) => {
			try {
				const res = await patchFile(id, { version, ...value });
				version = res.version;
				filesStore.refresh();
			} catch (err) {
				if (err instanceof ConflictError) {
					applyServer(err.current.version, err.current.title, err.current.body_md);
					notice = `Updated by ${err.current.updated_by_name ?? 'the other person'}`;
					fileSaver.cancel();
					return;
				}
				throw err;
			}
		},
		onState: (s, err) => {
			fileState = s;
			if (s === 'error') error = errorText(err);
		}
	});

	const noteSaver = new Autosaver<string>({
		save: async (value) => {
			await putNote(id, value);
		},
		onState: (s, err) => {
			noteState = s;
			if (s === 'error') error = errorText(err);
		}
	});

	function applyServer(v: number, t: string, b: string): void {
		version = v;
		title = t;
		body = b;
		if (doc) doc = { ...doc, version: v, title: t, body_md: b };
	}

	async function load(): Promise<void> {
		try {
			const detail = await getFile(id);
			doc = detail.file;
			applyServer(detail.file.version, detail.file.title, detail.file.body_md);
			notes = detail.notes;
			review = detail.review;
			comments = detail.comments;
			myNote = detail.notes.find((n) => n.author_user_id === me)?.body ?? '';
			editing = !detail.file.body_md;
			refs = detail.refs ?? [];
			liveRun = detail.run ?? null;
			loadError = '';
			// A handoff from AiR opens the AiF thread of the new File.
			if (filesStore.aifId === id) airOpen = true;
			schedulePoll();
		} catch (err) {
			loadError = err instanceof ApiError && err.status === 404 ? 'This File does not exist.' : errorText(err);
		}
	}

	/** True while an AiR run writes this File. */
	function runActive(r: FileRun | null): boolean {
		return r !== null && (r.state === 'queued' || r.state === 'running');
	}

	function schedulePoll(): void {
		if (pollTimer) clearTimeout(pollTimer);
		pollTimer = null;
		if (!gone && runActive(liveRun)) pollTimer = setTimeout(() => void poll(), POLL_MS);
	}

	/** Read the new File text while AiR writes it. A local edit in progress keeps its text. */
	async function poll(): Promise<void> {
		try {
			const live = await getFileLive(id, version);
			liveRun = live.run;
			const idle = !editing && fileState === 'saved';
			if (live.body_md !== null && idle) {
				applyServer(live.version, live.title, live.body_md);
				if (live.refs) refs = live.refs;
			}
			if (!runActive(live.run)) filesStore.refresh();
		} catch {
			// The next poll tries again.
		}
		schedulePoll();
	}

	/** A listing link in the text selects the listing on the map. */
	function openRef(type: string, rid: number): boolean {
		if (type !== 'listing') return false;
		mapCommands.selectListing(rid);
		return true;
	}

	let textRefs = $derived(refs.map((r) => ({ entity_type: r.type, entity_id: r.id, name: r.label })));
	let runLine = $derived.by(() => {
		const r = liveRun;
		if (!r) return '';
		if (runActive(r)) return r.progress.total ? `Researching… ${r.progress.done}/${r.progress.total}` : 'Researching…';
		if (r.state === 'done') return 'Done';
		if (r.state === 'cap_reached') return 'Stopped: budget limit';
		return r.state === 'cancelled' ? 'Cancelled' : 'Research failed';
	});

	onMount(() => {
		void load();
		void listUsers()
			.then((r) => {
				people = r.users;
				reviewer = r.users.find((p) => p.id !== me)?.id ?? null;
			})
			.catch(() => {});
		const onKey = (e: KeyboardEvent) => {
			if (e.key === 'Escape') void back();
		};
		window.addEventListener('keydown', onKey);
		return () => window.removeEventListener('keydown', onKey);
	});

	onDestroy(() => {
		gone = true;
		if (pollTimer) clearTimeout(pollTimer);
		void fileSaver.flush();
		void noteSaver.flush();
	});

	function onTitle(): void {
		notice = '';
		if (!title.trim()) return; // An empty title does not save. Blur restores the saved title.
		fileSaver.change({ title: title.trim(), body_md: body });
	}

	function onTitleBlur(): void {
		if (!title.trim() && doc) title = doc.title;
	}

	function onBody(): void {
		notice = '';
		fileSaver.change({ title: title.trim() || (doc?.title ?? ''), body_md: body });
	}

	async function back(): Promise<void> {
		await Promise.allSettled([fileSaver.flush(), noteSaver.flush()]);
		filesStore.close();
		filesStore.refresh();
	}

	async function run(step: () => Promise<void>): Promise<void> {
		busy = true;
		error = '';
		try {
			await step();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	function sendReview(e: SubmitEvent): void {
		e.preventDefault();
		if (reviewer === null) return;
		const who = reviewer;
		void run(async () => {
			review = (await requestReview(id, who, reviewNote)).review;
			flagging = false;
			reviewNote = '';
			filesStore.refresh();
		});
	}

	function markReviewed(): void {
		void run(async () => {
			review = (await finishReview(id)).review;
			filesStore.refresh();
		});
	}

	function sendComment(e: SubmitEvent): void {
		e.preventDefault();
		const text = commentText.trim();
		if (!text) return;
		void run(async () => {
			const { comment } = await addComment(id, text);
			comments = [...comments, comment];
			commentText = '';
		});
	}

	function setStatus(status: 'active' | 'archived'): void {
		void run(async () => {
			await fileSaver.flush();
			const res = await patchFile(id, { version, status });
			version = res.version;
			if (doc) doc = { ...doc, status, version: res.version };
			filesStore.refresh();
		});
	}

	function remove(): void {
		if (!confirm('Delete this File?')) return;
		void run(async () => {
			fileSaver.cancel();
			noteSaver.cancel();
			await deleteFile(id);
			filesStore.close();
			filesStore.refresh();
		});
	}

	function when(iso: string): string {
		const d = new Date(iso);
		return Number.isNaN(d.getTime()) ? '' : d.toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
	}
</script>

<section class="file" aria-label="File" data-testid="file-view">
	<header>
		<button type="button" class="back" data-testid="file-back" onclick={() => void back()} aria-label="Back to Files"
			>‹ Back</button
		>
		<span class="save" data-testid="save-state" aria-live="polite">{doc ? saveText : ''}</span>
	</header>

	{#if loadError}
		<p class="error" role="alert">{loadError}</p>
	{:else if doc}
		<input
			class="title"
			aria-label="Title"
			data-testid="file-title"
			maxlength={MAX_TITLE}
			bind:value={title}
			oninput={onTitle}
			onblur={onTitleBlur}
		/>
		<div class="meta">
			<span>{KIND_LABEL[doc.kind] ?? doc.kind}</span>
			{#if doc.status === 'archived'}<span>Archived</span>{/if}
			{#if doc.listing_id}
				<button type="button" class="link" onclick={() => doc?.listing_id && mapCommands.selectListing(doc.listing_id)}
					>Show on map</button
				>
			{/if}
		</div>
		{#if runLine}
			<p class="live" class:active={runActive(liveRun)} data-testid="file-live" data-state={liveRun?.state} role="status" aria-live="polite">
				{#if runActive(liveRun)}<span class="dots" aria-hidden="true"><i></i><i></i><i></i></span>{/if}
				<span>{runLine}</span>
			</p>
		{/if}
		{#if notice}<p class="notice" role="status" data-testid="file-notice">{notice}</p>{/if}
		{#if error}<p class="error" role="alert">{error}</p>{/if}

		<div class="block">
			<div class="row">
				<h3>Text</h3>
				<button type="button" class="small" data-testid="file-edit-toggle" onclick={() => (editing = !editing)}
					>{editing ? 'Preview' : 'Edit'}</button
				>
			</div>
			{#if editing}
				<textarea
					class="body"
					aria-label="File text"
					data-testid="file-body"
					rows="12"
					bind:value={body}
					oninput={onBody}
				></textarea>
			{:else if body.trim()}
				<div class="preview"><RichText text={body} refs={textRefs} onref={openRef} /></div>
			{:else}
				<p class="muted">Empty</p>
			{/if}
		</div>

		<div class="block">
			<h3>My notes</h3>
			<textarea
				aria-label="My notes"
				data-testid="my-note"
				rows="4"
				bind:value={myNote}
				oninput={() => noteSaver.change(myNote)}
			></textarea>
			{#each otherNotes as n (n.author_user_id)}
				<h3>{nameOf(n.author_user_id)}</h3>
				<p class="other-note" data-testid="other-note">{n.body}</p>
			{/each}
		</div>

		<div class="block" data-testid="review">
			<h3>Review</h3>
			{#if review?.state === 'open'}
				<p class="flag">
					{nameOf(review.requested_by)} asked {nameOf(review.reviewer_user_id)} to review.
					{#if review.note}<br /><span class="muted">{review.note}</span>{/if}
				</p>
				{#if me === review.reviewer_user_id || me === review.requested_by}
					<button type="button" class="primary" disabled={busy} data-testid="review-done" onclick={markReviewed}
						>Mark reviewed</button
					>
				{/if}
			{:else}
				{#if review?.state === 'done'}<p class="muted">Reviewed by {nameOf(review.reviewer_user_id)}</p>{/if}
				{#if flagging}
					<form class="stack" onsubmit={sendReview}>
						<select aria-label="Reviewer" bind:value={reviewer} data-testid="reviewer">
							{#each others as p (p.id)}<option value={p.id}>{p.display_name}</option>{/each}
						</select>
						<input aria-label="Review note" placeholder="Note (optional)" maxlength="2000" bind:value={reviewNote} />
						<div class="row">
							<button type="submit" class="primary" disabled={busy || reviewer === null} data-testid="review-send"
								>Send</button
							>
							<button type="button" onclick={() => (flagging = false)}>Cancel</button>
						</div>
					</form>
				{:else}
					<button type="button" data-testid="review-flag-button" disabled={others.length === 0} onclick={() => (flagging = true)}
						>Flag for review</button
					>
				{/if}
			{/if}
		</div>

		<div class="block">
			<h3>Comments</h3>
			<ul class="comments">
				{#each comments as c (c.id)}
					<li data-testid="comment">
						<span class="who">{nameOf(c.author_user_id)}</span>
						<span class="muted when">{when(c.created_at)}</span>
						<p>{c.body}</p>
					</li>
				{/each}
			</ul>
			<form class="stack" onsubmit={sendComment}>
				<textarea aria-label="Comment" placeholder="Comment" rows="2" maxlength="4000" bind:value={commentText}
				></textarea>
				<button type="submit" disabled={busy || !commentText.trim()} data-testid="comment-send">Send</button>
			</form>
		</div>

		<div class="block">
			<button
				type="button"
				class="air-toggle"
				aria-expanded={airOpen}
				data-testid="file-air-toggle"
				onclick={() => (airOpen = !airOpen)}>{airOpen ? '▾' : '▸'} AiF</button
			>
			{#if airOpen}<AirThread fileId={id} compact onfile={() => void poll()} />{/if}
		</div>

		<div class="row end">
			{#if doc.status === 'active'}
				<button type="button" class="small" disabled={busy} onclick={() => setStatus('archived')}>Archive</button>
			{:else}
				<button type="button" class="small" disabled={busy} onclick={() => setStatus('active')}>Restore</button>
			{/if}
			<button type="button" class="small danger" disabled={busy} onclick={remove}>Delete</button>
		</div>
	{:else}
		<p class="muted">Loading…</p>
	{/if}
</section>

<style>
	.file {
		position: absolute;
		z-index: 13;
		top: 0;
		right: 0;
		bottom: 0;
		width: min(480px, 100%);
		overflow-y: auto;
		background: var(--surface);
		border-left: 1px solid var(--border);
		box-shadow: var(--shadow);
		padding: calc(10px + var(--safe-top)) 14px calc(16px + var(--safe-bottom));
		display: flex;
		flex-direction: column;
		gap: 10px;
	}
	header {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: 8px;
	}
	.back {
		padding: 0 12px;
		font-weight: 600;
	}
	.save {
		font-size: 0.85rem;
		color: var(--text-2);
	}
	.title {
		font-size: 1.25rem;
		font-weight: 700;
		border-color: transparent;
		background: transparent;
		padding: 0 6px;
	}
	.title:hover,
	.title:focus {
		border-color: var(--border);
		background: var(--surface);
	}
	.meta {
		display: flex;
		gap: 10px;
		align-items: center;
		font-size: 0.85rem;
		color: var(--text-2);
		padding: 0 6px;
	}
	.link {
		min-height: 0;
		border: none;
		background: none;
		color: var(--accent);
		padding: 0;
		text-decoration: underline;
	}
	/* The state of the AiR run that writes this File. */
	.live {
		display: flex;
		align-items: center;
		gap: 8px;
		margin: 0;
		font-size: 0.85rem;
		font-weight: 550;
		color: var(--text-2);
	}
	.live.active {
		color: var(--accent);
	}
	.live[data-state='done'] {
		color: var(--campground);
	}
	.dots {
		display: inline-flex;
		gap: 4px;
	}
	.dots i {
		width: 6px;
		height: 6px;
		border-radius: 50%;
		background: var(--accent);
		animation: bob 1.2s infinite ease-in-out;
	}
	.dots i:nth-child(2) {
		animation-delay: 0.15s;
	}
	.dots i:nth-child(3) {
		animation-delay: 0.3s;
	}
	@keyframes bob {
		0%,
		80%,
		100% {
			opacity: 0.25;
			transform: translateY(0);
		}
		40% {
			opacity: 1;
			transform: translateY(-3px);
		}
	}
	@media (prefers-reduced-motion: reduce) {
		.dots i {
			animation-duration: 3s;
		}
	}
	.notice {
		margin: 0;
		background: var(--warn-bg);
		color: var(--warn-text);
		border-radius: var(--radius);
		padding: 8px 10px;
		font-size: 0.9rem;
	}
	.error {
		margin: 0;
		color: var(--danger);
		font-size: 0.9rem;
	}
	.block {
		border-top: 1px solid var(--border);
		padding-top: 10px;
		display: flex;
		flex-direction: column;
		gap: 6px;
	}
	h3 {
		font-size: 0.95rem;
		margin: 0;
	}
	.row {
		display: flex;
		gap: 8px;
		align-items: center;
		justify-content: space-between;
	}
	.row.end {
		justify-content: flex-end;
	}
	.small {
		min-height: 34px;
		padding: 0 12px;
		font-size: 0.9rem;
	}
	.danger {
		color: var(--danger);
	}
	textarea {
		width: 100%;
		border-radius: var(--radius);
		border: 1px solid var(--border);
		background: var(--surface);
		padding: 8px 10px;
		resize: vertical;
	}
	.body {
		min-height: 240px;
		font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
		font-size: 0.9rem;
	}
	.preview {
		padding: 0 6px;
	}
	.other-note {
		white-space: pre-wrap;
		margin: 0;
		background: var(--surface-2);
		border-radius: var(--radius);
		padding: 8px 10px;
	}
	.flag {
		margin: 0;
		background: var(--warn-bg);
		color: var(--warn-text);
		border-radius: var(--radius);
		padding: 8px 10px;
	}
	.stack {
		display: flex;
		flex-direction: column;
		gap: 6px;
	}
	.comments {
		list-style: none;
		margin: 0;
		padding: 0;
		display: flex;
		flex-direction: column;
		gap: 8px;
	}
	.comments p {
		margin: 2px 0 0;
		white-space: pre-wrap;
	}
	.who {
		font-weight: 600;
		font-size: 0.9rem;
	}
	.when {
		font-size: 0.8rem;
		margin-left: 6px;
	}
	.air-toggle {
		align-self: flex-start;
		min-height: 34px;
		font-weight: 600;
	}
	@media (max-width: 700px) {
		.file {
			width: 100%;
			border-left: none;
		}
	}
</style>
