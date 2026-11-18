<!--
	One File (AIR-PLAN S4, round 4 layout of the owner, 2026-11-17).
	mode "panel": next to the tile column on the map. The File content (text, then Notes) is the top half and
	  scrolls by itself. The AiF thread is the bottom half and is always visible. A handle changes the split.
	mode "wide" (the expanded File over the map) and "page" (/file/<id> in its own tab): three columns,
	  the AiF thread (full height), the File content, then the tile column (the tiles snippet).
	  On a phone the three parts are tabs: AiF, File and Files.
	The header has the title, "!" (flag for review), expand, open in a new tab and close.
	The text shows its start (the intro, or the first section) with "Show all". Each "## " section folds.
	The title and the text save automatically (800 ms after the last change). A change of the other person
	during the edit gives HTTP 409. The view then loads the server text.
-->
<script lang="ts">
	import { resolve } from '$app/paths';
	import { onDestroy, onMount, tick, type Snippet } from 'svelte';
	import AirThread from '../air/AirThread.svelte';
	import { ApiError, errorText } from '../api';
	import { dismiss } from '../components/dismiss';
	import { mapCommands } from '../scope/scope.svelte';
	import { session } from '../session.svelte';
	import RichText from '../text/RichText.svelte';
	import {
		ConflictError,
		finishReview,
		getFile,
		getFileLive,
		KIND_LABEL,
		listUsers,
		MAX_TITLE,
		patchFile,
		requestReview,
		type FileRef,
		type FileRun,
		type FileDoc,
		type NoteBlock,
		type Person,
		type Review
	} from './api';
	import { Autosaver, type SaveState } from './autosave';
	import { filesStore } from './files.svelte';
	import NoteBlocks from './NoteBlocks.svelte';
	import ListingCards from '../listing/ListingCards.svelte';
	import { leadText, listingIds, pickIds, splitSections } from './sections';

	interface Props {
		id: number;
		mode?: 'panel' | 'wide' | 'page';
		/** The tile column of the wide and page modes. */
		tiles?: Snippet;
		/** Close the File (panel and wide). */
		onclose?: () => void;
		/** Switch between the panel and the wide mode. */
		onexpand?: () => void;
		/** The title of the File, for the tab title of the page mode. */
		ontitle?: (title: string) => void;
		/** Round 4: the listings that the File text names. The File page shows them on its small map. */
		onlistings?: (ids: number[]) => void;
		/** The tab label of the tiles column on a phone. */
		tilesLabel?: string;
	}
	let { id, mode = 'panel', tiles, onclose, onexpand, ontitle, onlistings, tilesLabel = 'Files' }: Props = $props();

	let doc = $state<FileDoc | null>(null);
	let blocks = $state<NoteBlock[] | null>(null);
	let review = $state<Review | null>(null);
	let people = $state<Person[]>([]);
	let loadError = $state('');
	let error = $state('');
	let title = $state('');
	let body = $state('');
	let editing = $state(false);
	let showAll = $state(false);
	let fileState = $state<SaveState>('saved');
	let notice = $state('');
	let reviewer = $state<number | null>(null);
	let reviewNote = $state('');
	let flagOpen = $state(false);
	let busy = $state(false);
	let refs = $state<FileRef[]>([]);
	let liveRun = $state<FileRun | null>(null);
	let tab = $state<'aif' | 'file' | 'files'>('file');
	/** The share of the File content in the panel split, in percent. */
	let split = $state(50);
	let scroller: HTMLDivElement | undefined = $state();
	/** The last link or button that the user clicked in the File or in AiF. It stays in view on a mode change. */
	let lastClicked: Element | null = null;
	let notesView: NoteBlocks | undefined = $state();
	let pollTimer: ReturnType<typeof setTimeout> | null = null;
	let gone = false;
	const POLL_MS = 4000;
	let version = 1;

	let me = $derived(session.user?.id ?? 0);
	let others = $derived(people.filter((p) => p.id !== me));
	let saveText = $derived(fileState === 'error' ? 'Not saved' : fileState === 'saving' || fileState === 'pending' ? 'Saving…' : 'Saved');
	let parts = $derived(splitSections(body));
	let lead = $derived(leadText(body));
	let hasMore = $derived(parts.sections.length > (parts.intro ? 0 : 1) || lead.split('\n').length > 6 || lead.length > 480);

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

	function applyServer(v: number, t: string, b: string): void {
		version = v;
		title = t;
		body = b;
		if (doc) doc = { ...doc, version: v, title: t, body_md: b };
		ontitle?.(t);
	}

	async function load(): Promise<void> {
		try {
			const detail = await getFile(id);
			doc = detail.file;
			applyServer(detail.file.version, detail.file.title, detail.file.body_md);
			blocks = detail.note_blocks ?? [];
			review = detail.review;
			editing = false;
			refs = detail.refs ?? [];
			liveRun = detail.run ?? null;
			loadError = '';
			// A handoff from AiR shows the AiF tab on a phone.
			if (filesStore.aifId === id) tab = 'aif';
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

	/** A listing link in the text selects the listing on the map (the File page listens too). */
	function openRef(type: string, rid: number): boolean {
		if (type !== 'listing') return false;
		mapCommands.selectListing(rid, true);
		return true;
	}

	function pick(rid: number): void {
		mapCommands.selectListing(rid, true);
	}

	let fileListings = $derived(listingIds(body).join(','));
	$effect(() => {
		const ids = fileListings;
		onlistings?.(ids ? ids.split(',').map(Number) : []);
	});

	let textRefs = $derived(refs.map((r) => ({ entity_type: r.type, entity_id: r.id, name: r.label })));

	onMount(() => {
		void load();
		void listUsers()
			.then((r) => {
				people = r.users;
				reviewer = r.users.find((p) => p.id !== me)?.id ?? null;
			})
			.catch(() => {});
	});

	onDestroy(() => {
		gone = true;
		if (pollTimer) clearTimeout(pollTimer);
		void fileSaver.flush();
	});

	function onTitle(): void {
		notice = '';
		if (!title.trim()) return; // An empty title does not save. Blur restores the saved title.
		fileSaver.change({ title: title.trim(), body_md: body });
		ontitle?.(title.trim());
	}

	function onTitleBlur(): void {
		if (!title.trim() && doc) title = doc.title;
	}

	function onBody(): void {
		notice = '';
		fileSaver.change({ title: title.trim() || (doc?.title ?? ''), body_md: body });
	}

	async function close(): Promise<void> {
		await Promise.allSettled([fileSaver.flush(), notesView?.flush()]);
		filesStore.refresh();
		onclose?.();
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
			flagOpen = false;
			reviewNote = '';
			filesStore.refresh();
		});
	}

	function markReviewed(): void {
		void run(async () => {
			review = (await finishReview(id)).review;
			flagOpen = false;
			filesStore.refresh();
		});
	}

	function remember(e: MouseEvent): void {
		const t = e.target instanceof Element ? e.target.closest('a, button, [role="link"]') : null;
		if (t) lastClicked = t;
	}

	// A change from the wide view to the panel (a listing link opens the listing panel) keeps the clicked
	// link in view. The DOM stays, so the scroll position stays too.
	// svelte-ignore state_referenced_locally
	let lastMode = mode;
	$effect(() => {
		const m = mode;
		if (m === lastMode) return;
		lastMode = m;
		const el = lastClicked;
		if (el && el.isConnected) void tick().then(() => el.scrollIntoView({ block: 'nearest' }));
	});

	/** Drag the handle between the File content and AiF. */
	function startSplit(e: PointerEvent): void {
		const el = e.currentTarget as HTMLElement;
		const parent = el.parentElement;
		if (!parent) return;
		const box = parent.getBoundingClientRect();
		el.setPointerCapture(e.pointerId);
		const move = (ev: PointerEvent) => {
			split = Math.min(80, Math.max(20, ((ev.clientY - box.top) / box.height) * 100));
		};
		const up = () => {
			el.removeEventListener('pointermove', move);
			el.removeEventListener('pointerup', up);
		};
		el.addEventListener('pointermove', move);
		el.addEventListener('pointerup', up);
	}

	function splitKey(e: KeyboardEvent): void {
		if (e.key === 'ArrowUp') split = Math.max(20, split - 5);
		else if (e.key === 'ArrowDown') split = Math.min(80, split + 5);
	}

	let reviewOpen = $derived(review?.state === 'open');
</script>

{#snippet header()}
	<header class="head">
		<input class="title" aria-label="Title" data-testid="file-title" maxlength={MAX_TITLE} bind:value={title} oninput={onTitle} onblur={onTitleBlur} />
		<span class="save" data-testid="save-state" aria-live="polite">{doc ? saveText : ''}</span>
		<span class="flag-wrap">
			<button
				type="button"
				class="icon flag"
				class:on={reviewOpen}
				data-testid="review-flag-button"
				aria-label={reviewOpen ? 'In review' : 'Flag for review'}
				title={reviewOpen ? `${nameOf(review!.requested_by)} asked ${nameOf(review!.reviewer_user_id)} to review` : 'Flag for review'}
				aria-expanded={flagOpen}
				onclick={() => (flagOpen = !flagOpen)}>!</button
			>
			{#if flagOpen}
				<div class="pop" role="dialog" aria-label="Review" data-testid="review" use:dismiss={{ onclose: () => (flagOpen = false), ignore: '[data-testid="review-flag-button"]' }}>
					{#if reviewOpen && review}
						<p class="ask">
							{nameOf(review.requested_by)} asked {nameOf(review.reviewer_user_id)} to review.
							{#if review.note}<br /><span class="muted">{review.note}</span>{/if}
						</p>
						{#if me === review.reviewer_user_id || me === review.requested_by}
							<button type="button" class="primary" disabled={busy} data-testid="review-done" onclick={markReviewed}>Mark reviewed</button>
						{/if}
					{:else}
						{#if review?.state === 'done'}<p class="muted small">Reviewed by {nameOf(review.reviewer_user_id)}</p>{/if}
						<form class="stack" onsubmit={sendReview}>
							<select aria-label="Reviewer" bind:value={reviewer} data-testid="reviewer">
								{#each others as p (p.id)}<option value={p.id}>{p.display_name}</option>{/each}
							</select>
							<input aria-label="Review note" placeholder="Note (optional)" maxlength="2000" bind:value={reviewNote} />
							<button type="submit" class="primary" disabled={busy || reviewer === null} data-testid="review-send">Flag for review</button>
						</form>
					{/if}
				</div>
			{/if}
		</span>
		{#if mode !== 'page'}
			{#if onexpand}
				<button type="button" class="icon" data-testid="file-expand" aria-label={mode === 'wide' ? 'Collapse the File' : 'Expand the File'} title={mode === 'wide' ? 'Collapse' : 'Expand'} onclick={onexpand}>
					{#if mode === 'wide'}
						<svg viewBox="0 0 16 16" width="15" height="15" aria-hidden="true"><path d="M6 2v4H2M10 14v-4h4M2 6l4-4M14 10l-4 4" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" /></svg>
					{:else}
						<svg viewBox="0 0 16 16" width="15" height="15" aria-hidden="true"><path d="M2 6V2h4M14 10v4h-4M2 2l5 5M14 14l-5-5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" /></svg>
					{/if}
				</button>
			{/if}
			<a class="icon" href={resolve('/file/[id]', { id: String(id) })} target="_blank" rel="noopener noreferrer" data-testid="file-new-tab" aria-label="Open in a new tab" title="Open in a new tab">
				<svg viewBox="0 0 16 16" width="15" height="15" aria-hidden="true"><path d="M9 2h5v5M14 2L7 9M12 10v4H2V4h4" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" /></svg>
			</a>
			<button type="button" class="icon" data-testid="file-back" aria-label="Close the File" title="Close" onclick={() => void close()}>×</button>
		{/if}
	</header>
{/snippet}

{#snippet content()}
	<div class="content" data-testid="file-content">
		{#if loadError}
			<p class="error" role="alert">{loadError}</p>
		{:else if doc}
			<div class="meta">
				<span>{KIND_LABEL[doc.kind] ?? doc.kind}</span>
				{#if doc.status === 'archived'}<span>Archived</span>{/if}
				{#if doc.listing_id && mode !== 'page'}
					<button type="button" class="link" onclick={() => doc?.listing_id && mapCommands.selectListing(doc.listing_id, true)}>Show on map</button>
				{/if}
				<span class="grow"></span>
				<button type="button" class="link" data-testid="file-edit-toggle" onclick={() => (editing = !editing)}>{editing ? 'Done' : 'Edit'}</button>
			</div>
			{#if notice}<p class="notice" role="status" data-testid="file-notice">{notice}</p>{/if}
			{#if error}<p class="error" role="alert">{error}</p>{/if}

			{#if editing}
				<textarea class="body" aria-label="File text" data-testid="file-body" rows="14" bind:value={body} oninput={onBody}></textarea>
			{:else if !body.trim()}
				<p class="muted">Empty</p>
			{:else if !showAll}
				<div class="lead" class:clamped={hasMore} data-testid="file-lead"><RichText text={lead} refs={textRefs} onref={openRef} /></div>
				{@const leadPicks = pickIds(lead)}
				{#if leadPicks.length}<ListingCards ids={leadPicks} onpick={pick} />{/if}
				{#if hasMore}
					<button type="button" class="link more" data-testid="file-show-all" onclick={() => (showAll = true)}>
						Show all{parts.sections.length ? ` (${parts.sections.length} sections)` : ''}
					</button>
				{/if}
			{:else}
				<div class="full" data-testid="file-full">
					{#if parts.intro}
						<RichText text={parts.intro} refs={textRefs} onref={openRef} />
						{@const introPicks = pickIds(parts.intro)}
						{#if introPicks.length}<ListingCards ids={introPicks} onpick={pick} />{/if}
					{/if}
					{#each parts.sections as s, i (i)}
						<details class="section" open={!parts.intro && i === 0}>
							<summary>{s.heading}</summary>
							<RichText text={s.body} refs={textRefs} onref={openRef} />
							{#if pickIds(s.body).length}<ListingCards ids={pickIds(s.body)} onpick={pick} />{/if}
						</details>
					{/each}
				</div>
				<button type="button" class="link more" onclick={() => (showAll = false)}>Show less</button>
			{/if}

			<h3 class="notes-head">Notes</h3>
			{#if blocks}
				<NoteBlocks bind:this={notesView} fileId={id} {blocks} {people} {me} />
			{/if}
		{:else}
			<p class="muted">Loading…</p>
		{/if}
	</div>
{/snippet}

{#snippet aif()}
	<div class="aif" data-testid="file-aif">
		<AirThread fileId={id} onfile={() => void poll()} />
	</div>
{/snippet}

<!-- One DOM for each mode: a mode change moves the parts with CSS only. The File keeps its scroll position. -->
<section class="file" aria-label="File" data-testid="file-view" data-mode={mode} data-tab={tab} style:--top={`${split}%`}>
	{#if mode !== 'panel'}
		<div class="tabs" role="tablist" aria-label="File parts">
			<button type="button" role="tab" aria-selected={tab === 'aif'} onclick={() => (tab = 'aif')}>AiF</button>
			<button type="button" role="tab" aria-selected={tab === 'file'} onclick={() => (tab = 'file')}>File</button>
			{#if tiles}<button type="button" role="tab" aria-selected={tab === 'files'} onclick={() => (tab = 'files')}>{tilesLabel}</button>{/if}
		</div>
	{/if}
	<div class="col col-file" data-col="file">
		{@render header()}
		<div class="scroll" data-testid="file-scroll" bind:this={scroller} onclickcapture={remember}>{@render content()}</div>
	</div>
	{#if mode === 'panel'}
		<button type="button" class="handle" aria-label="Resize the File and AiF" title="Drag to resize" onpointerdown={startSplit} onkeydown={splitKey}></button>
	{/if}
	<div class="col col-aif" data-col="aif" onclickcapture={remember}>{@render aif()}</div>
	{#if tiles && mode !== 'panel'}<div class="col col-tiles" data-col="files">{@render tiles()}</div>{/if}
</section>

<style>
	.file {
		background: var(--surface);
		color: var(--text);
		min-height: 0;
		display: grid;
		grid-template-columns: minmax(0, 1fr);
	}
	/* Panel: next to the tile column. The File content on top, AiF below, a handle between. */
	.file[data-mode='panel'] {
		position: absolute;
		z-index: 13;
		top: 0;
		bottom: 0;
		right: var(--tiles-w, 300px);
		width: min(480px, calc(100% - var(--tiles-w, 300px)));
		border-left: 1px solid var(--border);
		box-shadow: var(--shadow);
		padding-top: var(--safe-top);
		grid-template-areas: 'file' 'handle' 'aif';
		grid-template-rows: var(--top) 8px minmax(0, 1fr);
		animation: slide-in 0.2s ease-out;
	}
	/* Wide (over the map) and page (its own tab): AiF, the File and the tiles side by side. */
	.file[data-mode='wide'],
	.file[data-mode='page'] {
		grid-template-areas: 'aif file tiles';
		grid-template-columns: minmax(300px, 1fr) minmax(340px, 1.4fr) 300px;
		grid-template-rows: minmax(0, 1fr);
	}
	.file[data-mode='wide']:not(:has(.col-tiles)),
	.file[data-mode='page']:not(:has(.col-tiles)) {
		grid-template-areas: 'aif file';
		grid-template-columns: minmax(300px, 1fr) minmax(340px, 1.4fr);
	}
	.file[data-mode='wide'] {
		position: absolute;
		z-index: 14;
		inset: 0;
		box-shadow: var(--shadow);
	}
	.file[data-mode='page'] {
		height: 100%;
	}
	@keyframes slide-in {
		from {
			transform: translateX(32px);
			opacity: 0.6;
		}
	}
	@media (prefers-reduced-motion: reduce) {
		.file[data-mode='panel'] {
			animation: none;
		}
	}
	.col {
		min-height: 0;
		min-width: 0;
		display: flex;
		flex-direction: column;
	}
	.col-file {
		grid-area: file;
	}
	.col-aif {
		grid-area: aif;
	}
	.col-tiles {
		grid-area: tiles;
		border-left: 1px solid var(--border);
	}
	/* The Profile button sits at the top right corner of the map. */
	.file[data-mode='wide'] .col-tiles {
		padding-top: calc(var(--shell-corner) - 10px);
	}
	.file:not([data-mode='panel']) .col-aif {
		border-right: 1px solid var(--border);
	}
	.file[data-mode='panel'] .col-aif {
		border-top: 1px solid var(--border);
	}
	.scroll {
		flex: 1;
		min-height: 0;
		overflow-y: auto;
		overflow-anchor: auto;
	}
	.handle {
		grid-area: handle;
		min-height: 0;
		height: 8px;
		padding: 0;
		border: none;
		border-radius: 0;
		background: var(--surface-2);
		cursor: row-resize;
		touch-action: none;
	}
	.handle:hover,
	.handle:focus-visible {
		background: color-mix(in srgb, var(--accent) 30%, var(--surface-2));
	}
	.aif {
		flex: 1;
		min-height: 0;
		display: flex;
	}
	.tabs {
		display: none;
		grid-area: tabs;
	}
	.head {
		display: flex;
		align-items: center;
		gap: 4px;
		padding: 8px 8px 6px 10px;
		border-bottom: 1px solid var(--border);
	}
	.title {
		flex: 1;
		min-width: 0;
		font-size: 1.15rem;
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
	.save {
		font-size: 0.78rem;
		color: var(--text-2);
		white-space: nowrap;
	}
	.icon {
		width: 32px;
		min-height: 32px;
		height: 32px;
		padding: 0;
		display: grid;
		place-items: center;
		border: none;
		background: none;
		color: var(--text-2);
		font-size: 1.3rem;
		line-height: 1;
		flex: none;
		border-radius: 8px;
	}
	.icon:hover {
		color: var(--accent);
		background: var(--surface-2);
	}
	.flag {
		font-weight: 800;
		font-size: 1.1rem;
	}
	.flag.on {
		color: var(--warn-text);
		background: var(--warn-bg);
	}
	.flag-wrap {
		position: relative;
	}
	.pop {
		position: absolute;
		z-index: 20;
		right: 0;
		top: 36px;
		width: 260px;
		background: var(--surface);
		border: 1px solid var(--border);
		border-radius: var(--radius);
		box-shadow: var(--shadow);
		padding: 10px;
		display: flex;
		flex-direction: column;
		gap: 8px;
	}
	.ask {
		margin: 0;
		font-size: 0.9rem;
	}
	.stack {
		display: flex;
		flex-direction: column;
		gap: 6px;
	}
	.small {
		font-size: 0.85rem;
		margin: 0;
	}
	.content {
		padding: 8px 14px 16px;
		display: flex;
		flex-direction: column;
		gap: 8px;
	}
	.meta {
		display: flex;
		gap: 10px;
		align-items: center;
		font-size: 0.82rem;
		color: var(--text-2);
	}
	.grow {
		flex: 1;
	}
	.link {
		min-height: 0;
		border: none;
		background: none;
		color: var(--accent);
		padding: 0;
		text-decoration: underline;
		font-size: 0.85rem;
	}
	.more {
		align-self: flex-start;
	}
	.lead.clamped {
		max-height: 9.5em;
		overflow: hidden;
		mask-image: linear-gradient(to bottom, #000 70%, transparent);
	}
	.section {
		border-top: 1px solid var(--border);
		padding: 6px 0;
	}
	.section summary {
		cursor: pointer;
		font-weight: 650;
	}
	.notes-head {
		font-size: 0.95rem;
		margin: 8px 0 0;
		border-top: 1px solid var(--border);
		padding-top: 8px;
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
	textarea.body {
		width: 100%;
		min-height: 240px;
		border-radius: var(--radius);
		border: 1px solid var(--border);
		background: var(--surface);
		padding: 8px 10px;
		resize: vertical;
		font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
		font-size: 0.9rem;
	}
	@media (max-width: 700px) {
		.file[data-mode='panel'] .head {
			padding-right: var(--shell-corner);
		}
		.file[data-mode='panel'] {
			left: 0;
			right: 0;
			width: 100%;
			z-index: 15;
		}
		.file[data-mode='wide'],
		.file[data-mode='page'],
		.file[data-mode='wide']:not(:has(.col-tiles)),
		.file[data-mode='page']:not(:has(.col-tiles)) {
			grid-template-areas: 'tabs' 'body';
			grid-template-columns: minmax(0, 1fr);
			grid-template-rows: auto minmax(0, 1fr);
		}
		.file:not([data-mode='panel']) .tabs {
			display: flex;
			gap: 4px;
			padding: calc(6px + var(--safe-top)) 8px 6px;
			border-bottom: 1px solid var(--border);
		}
		.tabs button {
			flex: 1;
			min-height: 36px;
		}
		.tabs button[aria-selected='true'] {
			border-color: var(--accent);
			color: var(--accent);
			font-weight: 600;
		}
		.file:not([data-mode='panel']) .col {
			grid-area: body;
			display: none;
			border: none;
		}
		.file[data-tab='aif'] .col-aif,
		.file[data-tab='file'] .col-file,
		.file[data-tab='files'] .col-tiles {
			display: flex;
		}
	}
</style>
