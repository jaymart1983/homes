<!--
	One File (AIR-PLAN S4, floating layout of the owner, 2026-11-18).
	mode "panel": a floating window on the map, next to the tile stack (a bottom sheet on a phone).
	  The AiF mascot bubble sits in its lower left corner. A click opens the AiF chat panel there.
	mode "wide" (the expanded File over the map): AiF and the File side by side.
	mode "page" (/file/<id> in its own tab): AiF, the File and the tiles snippet side by side.
	  On a phone the parts of "wide" and "page" are tabs: AiF, File and Files.
	The top shows the research status and the cost. The header has the title, the visit mark, "!" (flag for review),
	expand, open in a new tab, the "⋮" menu (Archive, Delete) and close.
	The text shows its start (the intro, or the first section) with "Show all". Each "## " section folds.
	The title and the text save automatically (800 ms after the last change). A change of the other person
	during the edit gives HTTP 409. The view then loads the server text.
-->
<script lang="ts">
	import { resolve } from '$app/paths';
	import { onDestroy, onMount, tick, type Snippet } from 'svelte';
	import { cubicOut } from 'svelte/easing';
	import Menu from '../admin/Menu.svelte';
	import AirThread from '../air/AirThread.svelte';
	import { Bubble } from '../air/bubble.svelte';
	import Mascot from '../air/Mascot.svelte';
	import { ApiError, errorText } from '../api';
	import { dismiss } from '../components/dismiss';
	import { mapCommands } from '../scope/scope.svelte';
	import { session } from '../session.svelte';
	import ShareButton from '../sharing/ShareButton.svelte';
	import RichText from '../text/RichText.svelte';
	import ResizeEdge from '../shell/ResizeEdge.svelte';
	import {
		ConflictError,
		deleteFile,
		finishReview,
		getFile,
		getFileLive,
		hasVisit,
		KIND_LABEL,
		listUsers,
		MAX_TITLE,
		patchFile,
		requestReview,
		setVisited,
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
	import { listingIds, pickIds, splitSections } from './sections';
	import './patterns.css';
	import { tileLook } from './tileLook';

	interface Props {
		id: number;
		mode?: 'panel' | 'wide' | 'page';
		/** The tile column of the page mode. */
		tiles?: Snippet;
		/** Close the File (panel and wide). */
		onclose?: () => void;
		/** Switch between the panel and the wide mode. */
		onexpand?: () => void;
		/** The title of the File, for the tab title of the page mode. */
		ontitle?: (title: string) => void;
		/** Round 4: the listings that the File text names. The File page shows them on its small map. */
		onlistings?: (ids: number[]) => void;
		/** The drag handle of the floating window (desktop): the width, its limits and the change. */
		resize?: { width: number; min: number; max: number; onwidth: (px: number) => void };
		/** The tab label of the tiles column on a phone. */
		tilesLabel?: string;
	}
	let { id, mode = 'panel', tiles, onclose, onexpand, ontitle, onlistings, tilesLabel = 'Files', resize }: Props = $props();

	let doc = $state<FileDoc | null>(null);
	let blocks = $state<NoteBlock[] | null>(null);
	let review = $state<Review | null>(null);
	let people = $state<Person[]>([]);
	let loadError = $state('');
	let error = $state('');
	let title = $state('');
	let body = $state('');
	let editing = $state(false);
	let fileState = $state<SaveState>('saved');
	let notice = $state('');
	let reviewer = $state<number | null>(null);
	let reviewNote = $state('');
	let flagOpen = $state(false);
	let busy = $state(false);
	let refs = $state<FileRef[]>([]);
	let liveRun = $state<FileRun | null>(null);
	/** The executive summary (owner, 2026-11-18). It shows folded at the top of the File. */
	let summary = $state('');
	let tab = $state<'aif' | 'file' | 'files'>('file');
	let scroller: HTMLDivElement | undefined = $state();
	/** The last link or button that the user clicked in the File or in AiF. It stays in view on a mode change. */
	let lastClicked: Element | null = null;
	let notesView: NoteBlocks | undefined = $state();
	let pollTimer: ReturnType<typeof setTimeout> | null = null;
	let gone = false;
	const POLL_MS = 4000;
	let version = 1;
	/** The AiF bubble of the panel mode. */
	const aif = new Bubble();
	// svelte-ignore state_referenced_locally
	const look = tileLook(id);

	let me = $derived(session.user?.id ?? 0);
	let others = $derived(people.filter((p) => p.id !== me));
	let saveText = $derived(fileState === 'error' ? 'Not saved' : fileState === 'saving' || fileState === 'pending' ? 'Saving…' : 'Saved');
	let parts = $derived(splitSections(body));
	let floating = $derived(mode === 'panel');
	/** The research status at the top: the AiF run line, else the run that writes this File. */
	let runText = $derived.by(() => {
		if (aif.state.runLine) return aif.state.runLine;
		if (runActive(liveRun)) {
			const p = liveRun!.progress;
			return `Researching${p.total ? ` · ${p.done}/${p.total}` : ''}`;
		}
		return '';
	});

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
			// The open marks the File seen. A tile that pulsed for new research stops (owner, 2026-11-18).
			if (filesStore.tiles.find((t) => t.id === id)?.research_new) filesStore.refresh();
			applyServer(detail.file.version, detail.file.title, detail.file.body_md);
			blocks = detail.note_blocks ?? [];
			review = detail.review;
			editing = false;
			refs = detail.refs ?? [];
			liveRun = detail.run ?? null;
			summary = detail.file.summary_md ?? '';
			loadError = '';
			// A handoff from AiR opens AiF: the chat panel, or the AiF tab on a phone.
			if (filesStore.aifId === id) {
				tab = 'aif';
				aif.set(true);
			}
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
			if (typeof live.summary_md === 'string') summary = live.summary_md;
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

	function toggleVisited(): void {
		if (!doc) return;
		const next = !doc.visited_at;
		void run(async () => {
			await setVisited(id, next);
			if (doc) doc = { ...doc, visited_at: next ? new Date().toISOString() : null };
			filesStore.refresh();
		});
	}

	function archive(): void {
		void run(async () => {
			await fileSaver.flush();
			await patchFile(id, { version, status: 'archived' });
			filesStore.refresh();
			onclose?.();
		});
	}

	function remove(): void {
		if (!confirm(`Delete the File "${title}"?`)) return;
		void run(async () => {
			fileSaver.cancel();
			await deleteFile(id);
			filesStore.refresh();
			onclose?.();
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

	/** The slide of the floating window. It takes as long as the map move (lib/shell/layout.ts). */
	function slide(node: Element, opts: { floating: boolean }) {
		const still = !opts.floating || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
		if (still) return { duration: 0 };
		const phone = window.innerWidth < 800;
		return {
			duration: 700,
			easing: cubicOut,
			css: (t: number, u: number) => (phone ? `transform: translateY(${u * 100}%)` : `transform: translateX(${u * 56}px); opacity: ${0.2 + 0.8 * t}`)
		};
	}

	let reviewOpen = $derived(review?.state === 'open');
</script>

{#snippet header()}
	<header class="head">
		<span class="chip fpat" data-pattern={look.pattern} style:--h={look.hue} aria-hidden="true"></span>
		<input class="title" aria-label="Title" data-testid="file-title" maxlength={MAX_TITLE} bind:value={title} oninput={onTitle} onblur={onTitleBlur} />
		<span class="save" class:quiet={saveText === 'Saved'} data-testid="save-state" aria-live="polite">{doc ? saveText : ''}</span>
		{#if doc && doc.mine !== false}
			<ShareButton itemType="file" itemId={doc.id} title="Share File" compact />
		{:else if doc && doc.owner_name}
			<span class="save" title="Shared File">{doc.owner_name}{doc.access === 'view' ? ' · View' : ''}</span>
		{/if}
		{#if hasVisit(doc)}
			<button
				type="button"
				class="visit"
				class:on={!!doc.visited_at}
				data-testid="file-visited"
				aria-pressed={!!doc.visited_at}
				disabled={busy}
				title={doc.visited_at ? `Visited ${doc.visited_at.slice(0, 10)}` : 'Mark visited'}
				aria-label="Visited"
				onclick={toggleVisited}>✓<span class="vword">Visited</span></button
			>
		{/if}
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
				<button type="button" class="icon wide-only" data-testid="file-expand" aria-label={mode === 'wide' ? 'Collapse the File' : 'Expand the File'} title={mode === 'wide' ? 'Collapse' : 'Expand'} onclick={onexpand}>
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
			<span class="file-menu" data-testid="file-menu">
				<Menu
					label="More for this File"
					buttonClass="icon"
					items={[
						{ label: 'Archive', run: archive },
						{ label: 'Delete', danger: true, run: remove }
					]}>⋮</Menu
				>
			</span>
			<button type="button" class="icon" data-testid="file-back" aria-label="Close the File" title="Close" onclick={() => void close()}>×</button>
		{/if}
	</header>
	{#if runText || aif.state.spend}
		<div class="status" data-testid="file-status">
			{#if runText}
				<span class="run" title="Research status"><Mascot kind="aif" thinking size={20} />{runText}</span>
				{#if aif.state.runCost > 0}<span title="Cost of this research">${aif.state.runCost.toFixed(2)}</span>{/if}
			{/if}
			<span class="grow"></span>
			{#if aif.state.spend}<span class="spend" title={aif.state.spendTitle}>{aif.state.spend}</span>{/if}
		</div>
	{/if}
{/snippet}

{#snippet content()}
	<div class="content" data-testid="file-content">
		{#if loadError}
			<p class="error" role="alert">{loadError}</p>
		{:else if doc}
			{#if summary.trim()}
				<details class="exec" data-testid="file-summary">
					<summary>Executive summary</summary>
					<RichText text={summary} refs={textRefs} onref={openRef} />
				</details>
			{/if}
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
			{:else}
				<!-- Owner, 2026-11-18: no "Show all". The intro shows, and each "## " section is a folded part. -->
				<div class="full" data-testid="file-full">
					{#if parts.intro}
						<RichText text={parts.intro} refs={textRefs} onref={openRef} />
						{@const introPicks = pickIds(parts.intro)}
						{#if introPicks.length}<ListingCards ids={introPicks} onpick={pick} />{/if}
					{/if}
					{#each parts.sections as s, i (i)}
						<details class="section">
							<summary>{s.heading}</summary>
							<RichText text={s.body} refs={textRefs} onref={openRef} />
							{#if pickIds(s.body).length}<ListingCards ids={pickIds(s.body)} onpick={pick} />{/if}
						</details>
					{/each}
				</div>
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

{#snippet aifLead()}
	{#if floating}<span class="who" aria-hidden="true"><Mascot kind="aif" thinking={aif.state.busy} size={24} /></span><span class="who-name">AiF</span>{/if}
{/snippet}
{#snippet aifTail()}
	{#if floating}
		<button type="button" class="icon small-icon" data-testid="aif-close" aria-label="Close AiF" title="Close" onclick={() => aif.set(false)}>
			<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M4 6l4 4 4-4" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" /></svg>
		</button>
	{/if}
{/snippet}

<!-- One DOM for each mode: a mode change moves the parts with CSS only. The File keeps its scroll position. -->
<section class="file" aria-label="File" data-testid="file-view" data-mode={mode} data-tab={tab} in:slide={{ floating }} out:slide={{ floating }}>
	{#if mode !== 'panel'}
		<div class="tabs" role="tablist" aria-label="File parts">
			<button type="button" role="tab" aria-selected={tab === 'aif'} onclick={() => (tab = 'aif')}>AiF</button>
			<button type="button" role="tab" aria-selected={tab === 'file'} onclick={() => (tab = 'file')}>File</button>
			{#if tiles && mode === 'page'}<button type="button" role="tab" aria-selected={tab === 'files'} onclick={() => (tab = 'files')}>{tilesLabel}</button>{/if}
		</div>
	{/if}
	<div class="col col-file" data-col="file">
		{@render header()}
		<div class="scroll" data-testid="file-scroll" bind:this={scroller} onclickcapture={remember}>{@render content()}</div>
	</div>
	<div
		class="col col-aif"
		class:open={aif.open}
		data-col="aif"
		data-testid="file-aif"
		inert={floating && !aif.open}
		onclickcapture={remember}
		use:dismiss={{ onclose: () => aif.set(false), ignore: '[data-testid="aif-bubble"], [data-testid="listing-panel"]', enabled: floating && aif.open }}
	>
		<AirThread fileId={id} onfile={() => void poll()} onstate={(s) => aif.update(s)} lead={aifLead} tail={aifTail} />
	</div>
	{#if floating}
		<button
			type="button"
			class="aif-bubble"
			data-testid="aif-bubble"
			data-busy={aif.state.busy}
			aria-expanded={aif.open}
			aria-label={aif.unread ? 'Open AiF, new reply' : aif.open ? 'Close AiF' : 'Open AiF'}
			title="AiF"
			onclick={() => aif.toggle()}
		>
			<Mascot kind="aif" thinking={aif.state.busy} unread={aif.unread} size={52} />
		</button>
	{/if}
	{#if tiles && mode === 'page'}<div class="col col-tiles" data-col="files">{@render tiles()}</div>{/if}
	{#if floating && resize}
		<ResizeEdge edge="left" width={resize.width} min={resize.min} max={resize.max} onwidth={resize.onwidth} label="Resize the File" />
	{/if}
</section>

<style>
	.file {
		background: var(--surface);
		color: var(--text);
		min-height: 0;
		display: grid;
		grid-template-columns: minmax(0, 1fr);
	}
	/* Panel: a floating window next to the tile stack. The page sets --file-w and --file-right. */
	.file[data-mode='panel'] {
		position: absolute;
		z-index: 13;
		top: calc(64px + var(--safe-top));
		bottom: 16px;
		right: var(--file-right, 84px);
		/* The window moves left for half-pulled tiles, with the same curve as the tiles. */
		transition: right 0.45s cubic-bezier(0.22, 0.8, 0.24, 1);
		width: var(--file-w, 50%);
		border: 1px solid var(--border);
		border-radius: 16px;
		box-shadow: 0 10px 34px rgba(0, 0, 0, 0.24);
		overflow: hidden;
		grid-template-areas: 'file';
		grid-template-rows: minmax(0, 1fr);
	}
	/* Wide (over the map) and page (its own tab): AiF, the File and the tiles side by side. */
	.file[data-mode='wide'],
	.file[data-mode='page'] {
		grid-template-areas: 'aif file tiles';
		grid-template-columns: minmax(300px, 1fr) minmax(340px, 1.4fr) 300px;
		grid-template-rows: minmax(0, 1fr);
	}
	.file[data-mode='wide'],
	.file[data-mode='page']:not(:has(.col-tiles)) {
		grid-template-areas: 'aif file';
		grid-template-columns: minmax(300px, 1fr) minmax(340px, 1.4fr);
	}
	.file[data-mode='wide'] {
		position: absolute;
		z-index: 14;
		top: calc(64px + var(--safe-top));
		bottom: 16px;
		left: 8px;
		right: var(--file-right, 84px);
		border: 1px solid var(--border);
		border-radius: 16px;
		overflow: hidden;
		box-shadow: 0 10px 34px rgba(0, 0, 0, 0.24);
	}
	.file[data-mode='page'] {
		height: 100%;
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
	.file:not([data-mode='panel']) .col-aif {
		border-right: 1px solid var(--border);
	}
	/* Panel: AiF is a chat panel that grows out of its bubble in the lower left corner. */
	.file[data-mode='panel'] .col-aif {
		position: absolute;
		z-index: 3;
		left: 10px;
		bottom: 74px;
		width: min(400px, calc(100% - 20px));
		height: min(520px, calc(100% - 150px));
		border: 1px solid var(--border);
		border-radius: 14px;
		overflow: hidden;
		box-shadow: 0 8px 26px rgba(0, 0, 0, 0.22);
		background: var(--surface);
		transform-origin: 26px calc(100% + 36px);
		transform: scale(0.2);
		opacity: 0;
		visibility: hidden;
		transition:
			transform 0.32s cubic-bezier(0.3, 0.7, 0.3, 1),
			opacity 0.2s ease,
			visibility 0s 0.32s;
	}
	.file[data-mode='panel'] .col-aif.open {
		transform: none;
		opacity: 1;
		visibility: visible;
		transition:
			transform 0.38s cubic-bezier(0.2, 0.9, 0.3, 1.1),
			opacity 0.2s ease,
			visibility 0s;
	}
	.aif-bubble {
		position: absolute;
		z-index: 4;
		left: 10px;
		bottom: 10px;
		width: 58px;
		height: 58px;
		min-height: 0;
		padding: 2px;
		border: none;
		border-radius: 50%;
		background: transparent;
		filter: drop-shadow(0 3px 6px rgba(0, 0, 0, 0.25));
		transition: transform 0.2s ease;
	}
	.aif-bubble:hover {
		transform: scale(1.06);
	}
	.aif-bubble:focus-visible {
		outline: 3px solid var(--accent);
		outline-offset: 2px;
	}
	.who {
		display: grid;
		margin: -4px 0 -4px -6px;
	}
	.who-name {
		font-weight: 650;
	}
	.small-icon {
		width: 30px;
		height: 30px;
		min-height: 30px;
		font-size: 1rem;
	}
	.scroll {
		flex: 1;
		min-height: 0;
		overflow-y: auto;
		overflow-anchor: auto;
	}
	/* Room for the AiF bubble below the last line. */
	.file[data-mode='panel'] .scroll {
		padding-bottom: 64px;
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
	.chip {
		flex: none;
		width: 12px;
		align-self: stretch;
		border-radius: 4px;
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
	.visit {
		flex: none;
		display: inline-flex;
		align-items: center;
		gap: 4px;
		min-height: 28px;
		padding: 0 10px;
		border-radius: 999px;
		font-size: 0.78rem;
		color: var(--text-2);
		white-space: nowrap;
	}
	.visit.on {
		color: var(--accent-text);
		background: var(--accent);
		border-color: var(--accent);
		font-weight: 650;
	}
	.status {
		display: flex;
		align-items: center;
		gap: 8px;
		padding: 4px 12px;
		font-size: 0.78rem;
		color: var(--text-2);
		border-bottom: 1px solid var(--border);
		background: var(--surface-2);
	}
	.run {
		display: inline-flex;
		align-items: center;
		gap: 4px;
		color: var(--text);
		font-weight: 550;
	}
	.icon,
	.file-menu :global(.icon) {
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
	.icon:hover,
	.file-menu :global(.icon:hover) {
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
	.section {
		border-top: 1px solid var(--border);
		padding: 6px 0;
	}
	.exec {
		border: 1px solid color-mix(in srgb, var(--accent) 35%, var(--border));
		background: color-mix(in srgb, var(--accent) 6%, var(--surface));
		border-radius: var(--radius);
		padding: 6px 10px;
	}
	.exec summary {
		cursor: pointer;
		font-weight: 650;
		font-size: 0.9rem;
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
	@media (prefers-reduced-motion: reduce) {
		.file[data-mode='panel'],
		.file[data-mode='panel'] .col-aif,
		.file[data-mode='panel'] .col-aif.open,
		.aif-bubble {
			transition: none;
		}
	}
	/* Phone: the File window is a bottom sheet. Wide and page show one part at a time, with tabs. */
	@media (max-width: 799px) {
		.file[data-mode='panel'] {
			top: auto;
			left: 0;
			right: 0;
			bottom: 0;
			width: 100%;
			height: 78%;
			z-index: 15;
			border-radius: 18px 18px 0 0;
			border-bottom: none;
		}
		.wide-only,
		.vword,
		.save.quiet {
			display: none;
		}
		.file[data-mode='wide'],
		.file[data-mode='page'],
		.file[data-mode='page']:not(:has(.col-tiles)) {
			grid-template-areas: 'tabs' 'body';
			grid-template-columns: minmax(0, 1fr);
			grid-template-rows: auto minmax(0, 1fr);
		}
		.file[data-mode='wide'] {
			inset: 0;
			border-radius: 0;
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
