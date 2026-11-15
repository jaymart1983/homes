<!--
	Plan > Notes: the Scouting plan (subsystem-shared-chat.md 7.3, work package CH-9).
	- A list of active notes, newest first. Filters: area, topic, person, AI client, stance, kind. Text search.
	- Each card: title, text, person, AI client, date, links as chips, "AI saved" mark.
	- Actions: Show on map, Replace (own notes), Archive (any note, with undo). Add note.
	- A Disagreements filter shows pairs of opposite stances. An Archived view lists archived notes with Restore.
	URL forms: ?note=<id> opens one note (the deep link /n/<id> of DL-01 can use it).
	?add=<type>:<id> opens Add note with a link to that record (the Plan section of a panel uses it).
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { page } from '$app/state';
	import { api, errorText } from '../../lib/api';
	import { KIND_LABEL, STANCE_LABEL, planApi } from '../../lib/plan/api';
	import NoteCard from '../../lib/plan/NoteCard.svelte';
	import NoteForm from '../../lib/plan/NoteForm.svelte';
	import {
		EMPTY_FILTERS,
		type AreaOption,
		type Disagreement,
		type EntityType,
		type NoteFilters,
		type PlanMeta,
		type PlanNote
	} from '../../lib/plan/types';

	const UNDO_MS = 8000;

	let meta = $state<PlanMeta | null>(null);
	let areas = $state<AreaOption[]>([]);
	let filters = $state<NoteFilters>({ ...EMPTY_FILTERS });
	let textInput = $state('');
	let notes = $state<PlanNote[]>([]);
	let cursor = $state<string | null>(null);
	let loading = $state(false);
	let error = $state('');
	let view = $state<'list' | 'disagreements'>('list');
	let pairs = $state<Disagreement[]>([]);
	let pairNotes = $state<Record<number, PlanNote>>({});
	let opened = $state<PlanNote | null>(null);
	let form = $state<{ replacing: PlanNote | null; preset: { type: EntityType; id: number; name: string | null }[]; key: number } | null>(null);
	let undo = $state<{ note: PlanNote; timer: ReturnType<typeof setTimeout> } | null>(null);
	let message = $state('');
	let loadCtrl: AbortController | null = null;

	let topicLabels = $derived(Object.fromEntries((meta?.topics ?? []).map((t) => [t.key, t.label])));
	let otherPersons = $derived((meta?.persons ?? []).filter((p) => p.id !== meta?.viewer_id));
	let filtered = $derived(
		Object.entries(filters).some(([k, v]) => k !== 'state' && v !== '') || filters.state !== 'active'
	);

	async function load(more = false) {
		loadCtrl?.abort();
		const ctrl = new AbortController();
		loadCtrl = ctrl;
		loading = true;
		error = '';
		try {
			const res = await planApi.notes(filters, more ? cursor : null, ctrl.signal);
			notes = more ? [...notes, ...res.notes] : res.notes;
			cursor = res.next_cursor;
		} catch (err) {
			if (!ctrl.signal.aborted) error = errorText(err);
		} finally {
			if (loadCtrl === ctrl) loading = false;
		}
	}

	async function loadDisagreements() {
		loading = true;
		error = '';
		try {
			const res = await planApi.disagreements();
			pairs = res.disagreements;
			pairNotes = Object.fromEntries(res.notes.map((n) => [n.note_id, n]));
		} catch (err) {
			error = errorText(err);
		} finally {
			loading = false;
		}
	}

	function setFilter<K extends keyof NoteFilters>(key: K, value: NoteFilters[K]) {
		filters = { ...filters, [key]: value };
		view = 'list';
		load();
	}

	function search(e: SubmitEvent) {
		e.preventDefault();
		setFilter('text', textInput);
	}

	function clearFilters() {
		textInput = '';
		filters = { ...EMPTY_FILTERS };
		view = 'list';
		load();
	}

	function showDisagreements() {
		view = view === 'disagreements' ? 'list' : 'disagreements';
		if (view === 'disagreements') loadDisagreements();
	}

	function replaceInLists(n: PlanNote) {
		notes = notes.map((x) => (x.note_id === n.note_id ? n : x));
		if (pairNotes[n.note_id]) pairNotes = { ...pairNotes, [n.note_id]: n };
		if (opened?.note_id === n.note_id) opened = n;
	}

	async function archive(n: PlanNote) {
		message = '';
		try {
			const res = await planApi.archive(n.note_id);
			replaceInLists(res.note);
			if (filters.state === 'active') notes = notes.filter((x) => x.note_id !== n.note_id);
			if (undo) clearTimeout(undo.timer);
			undo = { note: res.note, timer: setTimeout(() => (undo = null), UNDO_MS) };
		} catch (err) {
			message = errorText(err);
		}
	}

	async function restore(n: PlanNote) {
		message = '';
		try {
			const res = await planApi.restore(n.note_id);
			replaceInLists(res.note);
			if (filters.state === 'archived') notes = notes.filter((x) => x.note_id !== n.note_id);
			return res.note;
		} catch (err) {
			message = errorText(err);
			return null;
		}
	}

	async function undoArchive() {
		if (!undo) return;
		const { note, timer } = undo;
		clearTimeout(timer);
		undo = null;
		const back = await restore(note);
		if (back) {
			message = 'The note is active again.';
			if (filters.state === 'active') await load();
		}
	}

	function openForm(replacing: PlanNote | null, preset: { type: EntityType; id: number; name: string | null }[] = []) {
		form = { replacing, preset, key: Date.now() };
		requestAnimationFrame(() => document.getElementById('note-form-anchor')?.scrollIntoView({ block: 'start' }));
	}

	async function saved(n: PlanNote) {
		const wasReplace = !!form?.replacing;
		form = null;
		message = wasReplace ? 'The note is replaced. The old note is superseded.' : 'The note is saved.';
		if (opened && wasReplace) opened = n;
		await load();
	}

	async function presetFromQuery(value: string | null) {
		const m = /^(area|listing|place|event):([1-9][0-9]{0,15})$/.exec(value ?? '');
		if (!m) return;
		const type = m[1] as EntityType;
		const id = Number(m[2]);
		let name: string | null = null;
		if (type === 'area') name = areas.find((a) => a.id === id)?.name ?? null;
		if (type === 'listing') {
			try {
				name = (await api<{ address_line?: string }>(`/api/listings/${id}`)).address_line ?? null;
			} catch {
				name = null;
			}
		}
		openForm(null, [{ type, id, name }]);
	}

	onMount(() => {
		const params = page.url.searchParams;
		const noteId = Number(params.get('note'));
		(async () => {
			try {
				const [m, a] = await Promise.all([planApi.meta(), api<{ areas: AreaOption[] }>('/api/areas')]);
				meta = m;
				areas = a.areas;
			} catch (err) {
				error = errorText(err);
				return;
			}
			if (Number.isInteger(noteId) && noteId > 0) {
				try {
					opened = (await planApi.note(noteId)).note;
				} catch (err) {
					message = errorText(err);
				}
			}
			await presetFromQuery(params.get('add'));
		})();
		load();
		return () => {
			loadCtrl?.abort();
			if (undo) clearTimeout(undo.timer);
		};
	});
</script>

<svelte:head><title>Plan · Scout Guide</title></svelte:head>

<main class="page">
	<div class="head">
		<h1>Scouting plan</h1>
		<button class="primary" onclick={() => openForm(null)} disabled={!meta} data-testid="add-note">Add note</button>
	</div>
	<p class="muted intro">Notes from both of you and from your AI apps. Each note shows the person, the AI client and the date.</p>

	<div id="note-form-anchor"></div>
	{#if form && meta}
		{#key form.key}
			<NoteForm {meta} {areas} replacing={form.replacing} presetLinks={form.preset} onsaved={saved} oncancel={() => (form = null)} />
		{/key}
	{/if}

	{#if opened}
		<section aria-label="Opened note" data-testid="opened-note">
			<div class="opened-head">
				<h2>Opened note</h2>
				<button onclick={() => (opened = null)} aria-label="Close the opened note">×</button>
			</div>
			<NoteCard note={opened} {topicLabels} highlight onarchive={archive} onrestore={restore} onreplace={(n) => openForm(n)} />
		</section>
	{/if}

	<form class="search" onsubmit={search} role="search">
		<input type="search" placeholder="Search the notes" aria-label="Search the notes" bind:value={textInput} />
		<button type="submit">Search</button>
	</form>

	<div class="filters" aria-label="Filters" role="group">
		<select aria-label="Area" value={filters.area} onchange={(e) => setFilter('area', e.currentTarget.value)} data-testid="filter-area">
			<option value="">All areas</option>
			{#each areas as a (a.id)}<option value={String(a.id)}>{a.name} ({a.kind})</option>{/each}
		</select>
		<select aria-label="Topic" value={filters.topic} onchange={(e) => setFilter('topic', e.currentTarget.value)} data-testid="filter-topic">
			<option value="">All topics</option>
			{#each meta?.topics ?? [] as t (t.key)}<option value={t.key}>{t.label}</option>{/each}
		</select>
		<select aria-label="Person" value={filters.author} onchange={(e) => setFilter('author', e.currentTarget.value)} data-testid="filter-person">
			<option value="">Both persons</option>
			<option value="me">Me</option>
			{#each otherPersons as p (p.id)}<option value={String(p.id)}>{p.display_name}</option>{/each}
		</select>
		<select aria-label="AI client" value={filters.client} onchange={(e) => setFilter('client', e.currentTarget.value)} data-testid="filter-client">
			<option value="">All clients</option>
			{#each meta?.clients ?? [] as c (c.key)}<option value={c.key}>{c.label}</option>{/each}
		</select>
		<select aria-label="Stance" value={filters.stance} onchange={(e) => setFilter('stance', e.currentTarget.value)} data-testid="filter-stance">
			<option value="">All stances</option>
			{#each meta?.stances ?? [] as s (s)}<option value={s}>{STANCE_LABEL[s] ?? s}</option>{/each}
		</select>
		<select aria-label="Kind" value={filters.kind} onchange={(e) => setFilter('kind', e.currentTarget.value)} data-testid="filter-kind">
			<option value="">All kinds</option>
			{#each meta?.kinds ?? [] as k (k)}<option value={k}>{KIND_LABEL[k] ?? k}</option>{/each}
		</select>
	</div>
	<div class="toggles">
		<button class="chip" class:on={view === 'disagreements'} aria-pressed={view === 'disagreements'} onclick={showDisagreements} data-testid="filter-disagreements">
			Disagreements
		</button>
		<button
			class="chip"
			class:on={filters.state === 'archived'}
			aria-pressed={filters.state === 'archived'}
			onclick={() => setFilter('state', filters.state === 'archived' ? 'active' : 'archived')}
			data-testid="filter-archived"
		>
			Archived
		</button>
		{#if filtered || view !== 'list'}<button class="chip" onclick={clearFilters}>Clear filters</button>{/if}
	</div>

	{#if undo}
		<div class="toast" role="status" data-testid="undo-toast">
			<span>Note archived: {undo.note.title}</span>
			<button onclick={undoArchive} data-testid="undo">Undo</button>
		</div>
	{/if}
	{#if message}<p class="note" role="status">{message}</p>{/if}
	{#if error}<p class="error" role="alert">{error}</p>{/if}

	{#if view === 'disagreements'}
		{#if !loading && pairs.length === 0}
			<p class="muted">No disagreement. No link has a "likes" note and a "dislikes" note from different persons.</p>
		{/if}
		{#each pairs as d (`${d.link.type}:${d.link.id}`)}
			<section class="pair card" data-testid="disagreement">
				<h2>{d.link.name ?? `${d.link.type} ${d.link.id}`}</h2>
				<p class="muted">{d.summary}</p>
				<div class="sides">
					<div>
						<h3>Likes</h3>
						{#each d.likes_note_ids as id (id)}
							{#if pairNotes[id]}<NoteCard note={pairNotes[id]} {topicLabels} onarchive={archive} onreplace={(n) => openForm(n)} />{/if}
						{/each}
					</div>
					<div>
						<h3>Dislikes</h3>
						{#each d.dislikes_note_ids as id (id)}
							{#if pairNotes[id]}<NoteCard note={pairNotes[id]} {topicLabels} onarchive={archive} onreplace={(n) => openForm(n)} />{/if}
						{/each}
					</div>
				</div>
			</section>
		{/each}
	{:else}
		<div data-testid="note-list">
			{#each notes as n (n.note_id)}
				<NoteCard note={n} {topicLabels} onarchive={archive} onrestore={restore} onreplace={(x) => openForm(x)} />
			{/each}
		</div>
		{#if !loading && notes.length === 0 && !error}
			<p class="muted" data-testid="no-notes">{filtered ? 'No note matches the filters.' : 'No note yet. Add a note, or ask Claude or Gemini to send one through Scout.'}</p>
		{/if}
		{#if cursor}<button onclick={() => load(true)} disabled={loading}>Load more</button>{/if}
	{/if}
	{#if loading}<p class="muted">Loading…</p>{/if}
</main>

<style>
	.head {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: 12px;
		flex-wrap: wrap;
	}
	.head h1 {
		margin: 0;
	}
	.intro {
		margin: 8px 0 16px;
	}
	.search {
		display: flex;
		gap: 8px;
		margin-bottom: 8px;
	}
	.filters {
		display: grid;
		grid-template-columns: repeat(3, minmax(0, 1fr));
		gap: 8px;
		margin-bottom: 8px;
	}
	@media (max-width: 599px) {
		.filters {
			grid-template-columns: repeat(2, minmax(0, 1fr));
		}
	}
	.toggles {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
		margin-bottom: 16px;
	}
	.chip {
		border-radius: 999px;
		padding: 0 14px;
		font-size: 0.9rem;
	}
	.chip.on {
		border-color: var(--accent);
		color: var(--accent);
		font-weight: 600;
	}
	.toast {
		position: sticky;
		top: 8px;
		z-index: 5;
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: 12px;
		background: var(--text);
		color: var(--bg);
		border-radius: var(--radius);
		padding: 6px 6px 6px 14px;
		margin-bottom: 12px;
		box-shadow: var(--shadow);
	}
	.toast span {
		overflow-wrap: anywhere;
		min-width: 0;
	}
	.toast button {
		flex: 0 0 auto;
	}
	.opened-head {
		display: flex;
		align-items: center;
		justify-content: space-between;
	}
	.opened-head h2 {
		margin: 0;
		font-size: 1rem;
	}
	.opened-head button {
		width: var(--touch);
		padding: 0;
		border: none;
		background: none;
		font-size: 1.4rem;
	}
	.pair h2 {
		font-size: 1.1rem;
		margin-bottom: 4px;
	}
	.sides {
		display: grid;
		grid-template-columns: 1fr 1fr;
		gap: 12px;
	}
	@media (max-width: 599px) {
		.sides {
			grid-template-columns: 1fr;
		}
	}
	.sides h3 {
		font-size: 0.95rem;
		color: var(--text-2);
	}
</style>
