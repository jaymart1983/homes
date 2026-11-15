<!--
	Settings > Candidate search (subsystem-ai-agents.md section 5.3, PLAN.md section 13.7 row AG-2).
	The photo criteria of each AI-screened saved search: a list of criteria cards, one form, the criteria
	version and the change history with an undo. Each save goes through /api/criteria (scout/scout/core/criteria.py).
	There is no MCP write tool for criteria. A criteria request of an AI comes as a review item.
	Each value shows as Svelte text. The page makes no link and no image from a value.
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { resolve } from '$app/paths';
	import { api, errorText } from '../../../lib/api';
	import { originLabel, valueText, when } from '../../admin/data/data';

	type Importance = 'must' | 'nice';
	type WhereVisible = 'interior' | 'exterior' | 'view' | 'any';

	interface SearchRow {
		saved_search_id: number;
		name: string | null;
		criteria_version: number;
		live_count: number;
		total_count: number;
		ai_screen: boolean;
	}

	interface Criterion {
		id: number;
		key: string;
		label: string;
		definition: string;
		importance: Importance;
		weight: number;
		where_visible: WhereVisible;
		not_evidence: string | null;
		keywords: string[];
		photo_tags: string[];
		active: boolean;
		sort: number;
		live: boolean;
		hidden_at: string | null;
	}

	interface HistoryChange {
		criterion_id: number | string;
		action: string;
		field: string | null;
		old_value: unknown;
		new_value: unknown;
	}

	interface HistoryRow {
		change_set_id: number | null;
		at: string;
		actor: string | null;
		actor_label: string | null;
		origin: string | null;
		ai: boolean;
		undone_at: string | null;
		undone_by_label: string | null;
		can_undo: boolean;
		changes: HistoryChange[];
	}

	interface Detail {
		saved_search_id: number;
		name: string | null;
		criteria_version: number;
		live_count: number;
		max_active: number;
		criteria: Criterion[];
		history: HistoryRow[];
	}

	interface Verdict {
		listing_id: number;
		stage: string;
		verdict: string;
		confidence: string;
		reason: string;
		created_at: string;
		address_line: string | null;
		city: string | null;
	}

	interface FormState {
		id: number | null;
		key: string;
		label: string;
		definition: string;
		importance: Importance;
		weight: number;
		where_visible: WhereVisible;
		not_evidence: string;
		keywords: string;
		photo_tags: string;
		sort: number;
	}

	const WHERE: [WhereVisible, string][] = [
		['interior', 'Inside'],
		['exterior', 'Outside'],
		['view', 'View'],
		['any', 'Any photo']
	];

	let searches = $state<SearchRow[]>([]);
	let maxSearches = $state(3);
	let searchId = $state<number | null>(null);
	let otherId = $state('');
	let detail = $state<Detail | null>(null);
	let form = $state<FormState | null>(null);
	let busy = $state(false);
	let error = $state('');
	let message = $state('');
	let testFor = $state<number | null>(null);
	let verdicts = $state<Verdict[]>([]);

	onMount(loadSearches);

	async function loadSearches() {
		error = '';
		try {
			const r = await api<{ searches: SearchRow[]; limits: { max_searches: number } }>('/api/criteria');
			searches = r.searches;
			maxSearches = r.limits.max_searches;
			if (searchId === null && searches.length > 0) {
				const first = searches.find((s) => s.ai_screen) ?? searches[0];
				await open(first.saved_search_id);
			}
		} catch (err) {
			error = errorText(err);
		}
	}

	async function open(id: number) {
		searchId = id;
		form = null;
		testFor = null;
		await loadDetail();
	}

	function openOther(e: SubmitEvent) {
		e.preventDefault();
		const id = Number(otherId);
		if (!Number.isInteger(id) || id < 1) {
			error = 'Type a saved search number of 1 or more.';
			return;
		}
		otherId = '';
		open(id);
	}

	async function loadDetail() {
		if (searchId === null) return;
		error = '';
		try {
			detail = await api<Detail>(`/api/criteria/${searchId}`);
		} catch (err) {
			error = errorText(err);
		}
	}

	function searchName(s: { saved_search_id: number; name: string | null }): string {
		return s.name ? `${s.name} (#${s.saved_search_id})` : `Saved search #${s.saved_search_id}`;
	}

	function listText(v: string): string[] {
		return v
			.split(',')
			.map((x) => x.trim())
			.filter((x) => x.length > 0);
	}

	function startAdd() {
		message = '';
		form = {
			id: null,
			key: '',
			label: '',
			definition: '',
			importance: 'nice',
			weight: 3,
			where_visible: 'interior',
			not_evidence: '',
			keywords: '',
			photo_tags: '',
			sort: 100
		};
	}

	function startEdit(c: Criterion) {
		message = '';
		form = {
			id: c.id,
			key: c.key,
			label: c.label,
			definition: c.definition,
			importance: c.importance,
			weight: c.weight,
			where_visible: c.where_visible,
			not_evidence: c.not_evidence ?? '',
			keywords: c.keywords.join(', '),
			photo_tags: c.photo_tags.join(', '),
			sort: c.sort
		};
	}

	function suggestKey() {
		if (!form || form.id !== null || form.key) return;
		form.key = form.label
			.toLowerCase()
			.replace(/[^a-z0-9]+/g, '_')
			.replace(/^[^a-z]+/, '')
			.replace(/_+$/, '')
			.slice(0, 60);
	}

	async function save(e: SubmitEvent) {
		e.preventDefault();
		if (!form || searchId === null || !detail) return;
		busy = true;
		error = '';
		message = '';
		const values = {
			label: form.label,
			definition: form.definition,
			importance: form.importance,
			weight: Number(form.weight),
			where_visible: form.where_visible,
			not_evidence: form.not_evidence.trim() ? form.not_evidence : null,
			keywords: listText(form.keywords),
			photo_tags: listText(form.photo_tags),
			sort: Number(form.sort)
		};
		try {
			const r =
				form.id === null
					? await api<{ criteria_version: number }>(`/api/criteria/${searchId}`, {
							method: 'POST',
							body: { criterion: { key: form.key, ...values }, expected_version: detail.criteria_version }
						})
					: await api<{ criteria_version: number }>(`/api/criteria/${searchId}/${form.id}`, {
							method: 'POST',
							body: { changes: values, expected_version: detail.criteria_version }
						});
			message = `Saved. The criteria version is now ${r.criteria_version}.`;
			form = null;
			await Promise.all([loadDetail(), loadSearches()]);
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function setActive(c: Criterion, active: boolean) {
		if (searchId === null || !detail) return;
		busy = true;
		error = '';
		message = '';
		try {
			const path = active ? `/api/criteria/${searchId}/${c.id}` : `/api/criteria/${searchId}/${c.id}/remove`;
			const body = active
				? { changes: { active: true }, expected_version: detail.criteria_version }
				: { expected_version: detail.criteria_version };
			await api(path, { method: 'POST', body });
			message = active ? `"${c.label}" is in use again.` : `"${c.label}" is removed. Undo is in the history.`;
			await Promise.all([loadDetail(), loadSearches()]);
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function undo(h: HistoryRow) {
		if (h.change_set_id === null) return;
		busy = true;
		error = '';
		message = '';
		try {
			await api(`/api/changes/${h.change_set_id}/undo`, { method: 'POST' });
			message = 'The change is undone. The earlier values are back.';
			await Promise.all([loadDetail(), loadSearches()]);
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function test(c: Criterion) {
		if (searchId === null) return;
		if (testFor === c.id) {
			testFor = null;
			return;
		}
		error = '';
		try {
			const r = await api<{ verdicts: Verdict[] }>(`/api/criteria/${searchId}/${c.id}/recent`);
			verdicts = r.verdicts;
			testFor = c.id;
		} catch (err) {
			error = errorText(err);
		}
	}

	function changeText(ch: HistoryChange, labels: Map<number | string, string>): string {
		const name = labels.get(ch.criterion_id) ?? `criterion ${ch.criterion_id}`;
		switch (ch.action) {
			case 'insert':
				return `Added "${name}"`;
			case 'hide':
				return `Hid "${name}"`;
			case 'unhide':
				return `Showed "${name}" again`;
			case 'undo':
				return `Undo on "${name}"${ch.field ? `: ${ch.field}` : ''}`;
			default:
				if (ch.field === 'active') return ch.new_value === false ? `Removed "${name}"` : `Used "${name}" again`;
				return `"${name}" ${ch.field}: ${valueText(ch.old_value, 60)} → ${valueText(ch.new_value, 60)}`;
		}
	}

	let labels = $derived(new Map<number | string, string>((detail?.criteria ?? []).map((c) => [c.id, c.label])));
	let liveCriteria = $derived((detail?.criteria ?? []).filter((c) => c.live));
	let otherCriteria = $derived((detail?.criteria ?? []).filter((c) => !c.live));
	let full = $derived(detail !== null && detail.live_count >= detail.max_active);
</script>

<svelte:head><title>Candidate search · Scout Guide</title></svelte:head>

<main class="page">
	<p><a href={resolve('/settings')}>Settings</a></p>
	<h1>Candidate search</h1>
	<p class="muted">
		Photo criteria tell the candidate agent what to look for in the photos and the text. A must criterion only sorts a
		listing into a list. The AI never rejects a listing. Each saved search can have {detail?.max_active ?? 8} active
		criteria. {maxSearches} saved searches or fewer can have criteria. Each change increases the criteria version.
	</p>
	<p class="muted small">
		An AI app cannot change the criteria. A criteria request from Claude or Gemini comes to the
		<a href={resolve('/data/review')}>Review list</a>.
	</p>

	<section class="card" aria-labelledby="search-h">
		<h2 id="search-h">Saved search</h2>
		{#if searches.length > 0}
			<div class="chips" role="group" aria-label="Saved searches">
				{#each searches as s (s.saved_search_id)}
					<button class:primary={s.saved_search_id === searchId} onclick={() => open(s.saved_search_id)}>
						{searchName(s)} · {s.live_count} active
					</button>
				{/each}
			</div>
		{:else}
			<p class="muted">No saved search has photo criteria yet.</p>
		{/if}
		<form class="other" onsubmit={openOther}>
			<label for="other-id">Open another saved search by number</label>
			<div class="row">
				<input id="other-id" inputmode="numeric" pattern="[0-9]*" bind:value={otherId} placeholder="For example 1" />
				<button type="submit">Open</button>
			</div>
		</form>
	</section>

	{#if message}<p class="note" role="status">{message}</p>{/if}
	{#if error}<p class="error" role="alert">{error}</p>{/if}

	{#if detail}
		<section class="card" aria-labelledby="criteria-h" data-testid="criteria">
			<div class="head">
				<h2 id="criteria-h">{searchName(detail)}</h2>
				<span class="muted" data-testid="criteria-version">Version {detail.criteria_version}</span>
			</div>
			<p class="muted small">{detail.live_count} of {detail.max_active} active criteria.</p>

			{#if liveCriteria.length === 0}
				<p class="muted">This search has no active criterion. The candidate agent does not screen it.</p>
			{/if}
			<ul class="criteria">
				{#each liveCriteria as c (c.id)}
					<li class="crit">
						<div class="crit-head">
							<strong>{c.label}</strong>
							<span class="tag" class:must={c.importance === 'must'}>{c.importance === 'must' ? 'Must' : 'Nice'}</span>
						</div>
						<p class="def">{c.definition}</p>
						<p class="muted small">
							Weight {c.weight} · {WHERE.find((w) => w[0] === c.where_visible)?.[1] ?? c.where_visible} · key
							<span class="mono">{c.key}</span>
						</p>
						{#if c.not_evidence}<p class="muted small">Not evidence: {c.not_evidence}</p>{/if}
						{#if c.keywords.length}<p class="muted small">Words: {c.keywords.join(', ')}</p>{/if}
						{#if c.photo_tags.length}<p class="muted small">Room tags: {c.photo_tags.join(', ')}</p>{/if}
						<div class="actions">
							<button disabled={busy} onclick={() => startEdit(c)}>Edit</button>
							<button disabled={busy} onclick={() => setActive(c, false)}>Remove</button>
							<button disabled={busy} onclick={() => test(c)}>{testFor === c.id ? 'Close the test' : 'Test this criterion'}</button>
						</div>
						{#if testFor === c.id}
							<div class="test" data-testid="criterion-test">
								<p class="muted small">Screened listings shown: {verdicts.length} (20 or fewer). This test sends no AI request.</p>
								{#if verdicts.length === 0}
									<p class="muted small">No listing was screened with this criterion yet.</p>
								{/if}
								<ul>
									{#each verdicts as v (v.listing_id)}
										<li>
											<strong>{v.verdict}</strong> ({v.confidence}, {v.stage}) · {v.address_line ?? `Listing ${v.listing_id}`}{v.city
												? `, ${v.city}`
												: ''}
											<div class="muted small">{v.reason}</div>
										</li>
									{/each}
								</ul>
							</div>
						{/if}
					</li>
				{/each}
			</ul>

			{#if !form}
				<button class="primary" disabled={busy || full} onclick={startAdd}>Add a criterion</button>
				{#if full}<p class="muted small">Remove a criterion before you add one.</p>{/if}
			{/if}

			{#if otherCriteria.length > 0}
				<h3>Removed criteria</h3>
				<ul class="criteria">
					{#each otherCriteria as c (c.id)}
						<li class="crit removed">
							<div class="crit-head">
								<span>{c.label}</span>
								<span class="mono small">{c.key}</span>
							</div>
							{#if c.hidden_at}
								<p class="muted small">An undo removed this criterion. Add it again with the key {c.key}.</p>
							{:else}
								<button disabled={busy || full} onclick={() => setActive(c, true)}>Use again</button>
							{/if}
						</li>
					{/each}
				</ul>
			{/if}
		</section>

		{#if form}
			<section class="card" aria-labelledby="form-h">
				<h2 id="form-h">{form.id === null ? 'Add a criterion' : `Edit "${form.label}"`}</h2>
				<form onsubmit={save}>
					<label for="c-label">Label (60 characters or fewer, shown on the chips)</label>
					<input id="c-label" maxlength="60" required bind:value={form.label} onblur={suggestKey} />
					{#if form.id === null}
						<label for="c-key">Key (lower case letters, digits and _. It cannot change later.)</label>
						<input id="c-key" class="mono" maxlength="60" pattern="[a-z][a-z0-9_]*" required bind:value={form.key} />
					{/if}
					<label for="c-def">Definition (400 characters or fewer). Say what a photo must show.</label>
					<textarea id="c-def" maxlength="400" rows="4" required bind:value={form.definition}></textarea>
					<div class="grid">
						<div>
							<label for="c-imp">Importance</label>
							<select id="c-imp" bind:value={form.importance}>
								<option value="must">Must</option>
								<option value="nice">Nice</option>
							</select>
						</div>
						<div>
							<label for="c-weight">Weight</label>
							<select id="c-weight" bind:value={form.weight}>
								{#each [1, 2, 3, 4, 5] as w (w)}<option value={w}>{w}</option>{/each}
							</select>
						</div>
						<div>
							<label for="c-where">Where a photo shows it</label>
							<select id="c-where" bind:value={form.where_visible}>
								{#each WHERE as [v, text] (v)}<option value={v}>{text}</option>{/each}
							</select>
						</div>
						<div>
							<label for="c-sort">Order</label>
							<input id="c-sort" type="number" min="0" max="32767" bind:value={form.sort} />
						</div>
					</div>
					<label for="c-not">Not evidence (optional)</label>
					<textarea id="c-not" maxlength="400" rows="2" bind:value={form.not_evidence}></textarea>
					<label for="c-words">Words in the description (comma between items)</label>
					<input id="c-words" bind:value={form.keywords} />
					<label for="c-tags">Room tags of the photos (comma between items, for example Living)</label>
					<input id="c-tags" bind:value={form.photo_tags} />
					<div class="actions">
						<button class="primary" type="submit" disabled={busy}>Save</button>
						<button type="button" disabled={busy} onclick={() => (form = null)}>Cancel</button>
					</div>
				</form>
			</section>
		{/if}

		<section class="card" aria-labelledby="hist-h">
			<h2 id="hist-h">Change history</h2>
			{#if detail.history.length === 0}<p class="muted">No change yet.</p>{/if}
			<ul class="history" data-testid="criteria-history">
				{#each detail.history as h, i (h.change_set_id ?? `row-${i}`)}
					<li>
						<div class="meta">
							<span>
								{h.actor_label ?? h.actor ?? 'Unknown'}
								{#if h.ai}<span class="tag ai">AI changed</span>{/if}
								{#if h.origin}<span class="muted"> · {originLabel(h.origin)}</span>{/if}
							</span>
							<span class="muted">{when(h.at)}</span>
						</div>
						<ul class="changes">
							{#each h.changes as ch, j (j)}
								<li class:undo-row={ch.action === 'undo'}>{changeText(ch, labels)}</li>
							{/each}
						</ul>
						{#if h.undone_at}
							<p class="muted small">Undone by {h.undone_by_label ?? 'a person'} {when(h.undone_at)}</p>
						{:else if h.can_undo}
							<button disabled={busy} onclick={() => undo(h)}>Undo</button>
						{/if}
					</li>
				{/each}
			</ul>
		</section>
	{/if}
</main>

<style>
	.small {
		font-size: 0.85rem;
	}
	.chips {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
	}
	.row {
		display: flex;
		gap: 8px;
	}
	.row input {
		flex: 1;
		min-width: 0;
	}
	.head {
		display: flex;
		justify-content: space-between;
		align-items: baseline;
		gap: 8px;
		flex-wrap: wrap;
	}
	.criteria,
	.history,
	.changes,
	.test ul {
		list-style: none;
		padding: 0;
		margin: 0;
	}
	.crit {
		border-top: 1px solid var(--border);
		padding: 12px 0;
	}
	.crit-head {
		display: flex;
		justify-content: space-between;
		gap: 8px;
		align-items: center;
		overflow-wrap: anywhere;
	}
	.removed {
		opacity: 0.8;
	}
	.def {
		margin: 6px 0;
		white-space: pre-wrap;
		overflow-wrap: anywhere;
	}
	.crit p {
		margin: 4px 0;
	}
	.tag {
		font-size: 0.75rem;
		padding: 2px 8px;
		border-radius: 999px;
		border: 1px solid var(--border);
		white-space: nowrap;
	}
	.tag.must {
		background: var(--accent);
		color: var(--accent-text);
		border-color: var(--accent);
	}
	.tag.ai {
		background: var(--warn-bg);
		color: var(--warn-text);
		margin-left: 6px;
	}
	.actions {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
		margin-top: 8px;
	}
	.test {
		margin-top: 8px;
		padding: 8px 12px;
		border-left: 3px solid var(--border);
	}
	.test li {
		padding: 4px 0;
		overflow-wrap: anywhere;
	}
	textarea {
		width: 100%;
		padding: 8px 12px;
		border-radius: var(--radius);
		border: 1px solid var(--border);
		background: var(--surface);
		box-sizing: border-box;
		resize: vertical;
	}
	.grid {
		display: grid;
		grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
		gap: 0 12px;
	}
	.history > li {
		border-top: 1px solid var(--border);
		padding: 10px 0;
	}
	.meta {
		display: flex;
		justify-content: space-between;
		flex-wrap: wrap;
		gap: 8px;
		font-size: 0.9rem;
	}
	.changes li {
		font-size: 0.85rem;
		padding: 2px 0;
		overflow-wrap: anywhere;
	}
	.undo-row {
		color: var(--text-2);
	}
	h3 {
		margin-top: 16px;
		font-size: 1rem;
	}
</style>
