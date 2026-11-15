<!--
	Plan > Profile: the preference profile of the couple (PLAN.md sections 4.5, 8.2 and 9.4, work package JRN-02).
	- The active items by person and topic. The journal job adds and changes items. A person can add an item.
	- Actions on each item: Edit, Lock or Unlock, Reject, and "Suggest criterion".
	- Each change shows an Undo for 8 seconds. The undo reverses the change set of the change.
	- The Rejected view lists the rejected items with Restore.
	- "Suggest criterion" adds a review item only. It never changes a photo criterion.
	A statement is AI text or person text. It is data. Svelte escapes each value.
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { resolve } from '$app/paths';
	import { api, errorText } from '../../../lib/api';
	import EvidenceLinks from '../../../lib/plan/EvidenceLinks.svelte';
	import Info from '../../../lib/plan/Info.svelte';
	import {
		POLARITY_LABEL,
		profileApi,
		type ItemDraft,
		type Polarity,
		type ProfileItem,
		type ProfilePage
	} from '../../../lib/plan/profile';

	const UNDO_MS = 8000;
	const POLARITIES: Polarity[] = ['likes', 'dislikes', 'must', 'avoid'];
	const PLACES = ['interior', 'exterior', 'view', 'any'] as const;

	type Draft = { statement: string; topic: string; polarity: Polarity; strength: number; person: string };
	type Suggest = { id: number; search: string; where: (typeof PLACES)[number]; label: string };

	let data = $state<ProfilePage | null>(null);
	let view = $state<'active' | 'rejected'>('active');
	let loading = $state(true);
	let error = $state('');
	let message = $state('');
	let busy = $state(false);
	let editing = $state<number | 'new' | null>(null);
	let draft = $state<Draft>(emptyDraft());
	let suggest = $state<Suggest | null>(null);
	let searches = $state<{ id: number; name: string }[]>([]);
	let undo = $state<{ changeSetId: number; text: string; timer: ReturnType<typeof setTimeout> } | null>(null);

	// Groups: the shared items first, then each person. Inside a group, the items keep the server order (topic).
	let groups = $derived.by(() => {
		const out: { key: string; name: string; topics: { key: string; label: string; items: ProfileItem[] }[] }[] = [];
		for (const item of data?.items ?? []) {
			const key = item.person_user_id === null ? 'both' : String(item.person_user_id);
			let group = out.find((g) => g.key === key);
			if (!group) {
				group = { key, name: item.person === 'both' ? 'Both' : item.person, topics: [] };
				out.push(group);
			}
			let topic = group.topics.find((t) => t.key === item.topic);
			if (!topic) {
				topic = { key: item.topic, label: item.topic_label, items: [] };
				group.topics.push(topic);
			}
			topic.items.push(item);
		}
		return out;
	});

	function emptyDraft(): Draft {
		return { statement: '', topic: 'other', polarity: 'likes', strength: 2, person: '' };
	}

	async function load() {
		loading = true;
		error = '';
		try {
			data = await profileApi.profile(view);
		} catch (err) {
			error = errorText(err);
		} finally {
			loading = false;
		}
	}

	function setView(value: 'active' | 'rejected') {
		view = value;
		editing = null;
		suggest = null;
		load();
	}

	function offerUndo(changeSetId: number | null, text: string) {
		if (undo) clearTimeout(undo.timer);
		undo = changeSetId === null ? null : { changeSetId, text, timer: setTimeout(() => (undo = null), UNDO_MS) };
	}

	async function run(text: string, fn: () => Promise<{ change_set_id: number | null; changed: boolean }>) {
		busy = true;
		message = '';
		try {
			const res = await fn();
			if (res.changed) offerUndo(res.change_set_id, text);
			await load();
			return true;
		} catch (err) {
			message = errorText(err);
			return false;
		} finally {
			busy = false;
		}
	}

	async function doUndo() {
		if (!undo) return;
		const { changeSetId, timer } = undo;
		clearTimeout(timer);
		undo = null;
		busy = true;
		message = '';
		try {
			await profileApi.undo(changeSetId);
			message = 'Undone.';
			await load();
		} catch (err) {
			message = errorText(err);
		} finally {
			busy = false;
		}
	}

	function startEdit(item: ProfileItem) {
		suggest = null;
		editing = item.preference_id;
		draft = {
			statement: item.statement,
			topic: item.topic,
			polarity: item.polarity,
			strength: item.strength,
			person: item.person_user_id === null ? '' : String(item.person_user_id)
		};
	}

	function startAdd() {
		suggest = null;
		editing = 'new';
		draft = emptyDraft();
	}

	function draftValues(): ItemDraft {
		return {
			statement: draft.statement,
			topic: draft.topic,
			polarity: draft.polarity,
			strength: Number(draft.strength),
			person_user_id: draft.person === '' ? null : Number(draft.person)
		};
	}

	async function save(e: SubmitEvent) {
		e.preventDefault();
		const target = editing;
		if (target === null) return;
		const values = draftValues();
		const ok = await run(target === 'new' ? 'Item added.' : 'Item changed.', () =>
			target === 'new' ? profileApi.add(values) : profileApi.edit(target, values)
		);
		if (ok) editing = null;
	}

	async function startSuggest(item: ProfileItem) {
		editing = null;
		message = '';
		if (!searches.length) {
			try {
				const res = await api<{ saved_searches: { id: number; name: string }[] }>('/api/saved-searches');
				searches = res.saved_searches;
			} catch (err) {
				message = errorText(err);
				return;
			}
		}
		if (!searches.length) {
			message = 'Save a search first.';
			return;
		}
		suggest = { id: item.preference_id, search: String(searches[0].id), where: 'any', label: item.statement.slice(0, 60) };
	}

	async function sendSuggest(e: SubmitEvent) {
		e.preventDefault();
		if (!suggest) return;
		busy = true;
		message = '';
		try {
			const res = await profileApi.suggestCriterion(suggest.id, {
				saved_search_id: Number(suggest.search),
				where_visible: suggest.where,
				label: suggest.label
			});
			message = res.created ? 'Suggestion sent to the review list.' : 'This suggestion is in the review list.';
			suggest = null;
		} catch (err) {
			message = errorText(err);
		} finally {
			busy = false;
		}
	}

	onMount(() => {
		load();
		return () => {
			if (undo) clearTimeout(undo.timer);
		};
	});
</script>

<svelte:head><title>Profile · Scout Guide</title></svelte:head>

{#snippet form(isNew: boolean)}
	<form class="card form" onsubmit={save} data-testid="item-form">
		<label>
			Statement
			<textarea bind:value={draft.statement} maxlength="200" rows="2" required></textarea>
		</label>
		<div class="grid">
			<label>
				Person
				<select bind:value={draft.person}>
					<option value="">Both</option>
					{#each data?.persons ?? [] as p (p.id)}<option value={String(p.id)}>{p.name}</option>{/each}
				</select>
			</label>
			<label>
				Topic
				<select bind:value={draft.topic}>
					{#each data?.topics ?? [] as t (t.key)}<option value={t.key}>{t.label}</option>{/each}
				</select>
			</label>
			<label>
				Kind
				<select bind:value={draft.polarity}>
					{#each POLARITIES as p (p)}<option value={p}>{POLARITY_LABEL[p]}</option>{/each}
				</select>
			</label>
			<label>
				Strength
				<select bind:value={draft.strength}>
					<option value={1}>1</option>
					<option value={2}>2</option>
					<option value={3}>3</option>
				</select>
			</label>
		</div>
		<div class="actions">
			<button class="primary" type="submit" disabled={busy} data-testid="save-item">{isNew ? 'Add' : 'Save'}</button>
			<button type="button" onclick={() => (editing = null)}>Cancel</button>
			{#if !isNew}<Info text="A saved edit locks the item. The journal does not change a locked item." />{/if}
		</div>
	</form>
{/snippet}

<main class="page">
	<div class="head">
		<h1>Profile</h1>
		<Info text="The Scouting journal keeps this profile from your notes, marks and conversation summaries. Lock an item to stop journal changes. Reject an item to remove it. Your AI apps read the active items." />
		<span class="spacer"></span>
		<button class="primary" onclick={startAdd} disabled={!data || view !== 'active'} data-testid="add-item">Add item</button>
	</div>

	<div class="toggles" role="group" aria-label="View">
		<button class="chip" class:on={view === 'active'} aria-pressed={view === 'active'} onclick={() => setView('active')}>Active</button>
		<button class="chip" class:on={view === 'rejected'} aria-pressed={view === 'rejected'} onclick={() => setView('rejected')} data-testid="view-rejected">
			Rejected
		</button>
	</div>

	{#if undo}
		<div class="toast" role="status" data-testid="undo-toast">
			<span>{undo.text}</span>
			<button onclick={doUndo} disabled={busy} data-testid="undo">Undo</button>
		</div>
	{/if}
	{#if message}<p class="note" role="status" data-testid="profile-message">{message}</p>{/if}
	{#if error}<p class="error" role="alert">{error}</p>{/if}

	{#if editing === 'new'}{@render form(true)}{/if}

	<div data-testid="profile-list">
		{#each groups as group (group.key)}
			<section class="group" aria-label={group.name} data-testid="profile-group">
				<h2>{group.name}</h2>
				{#each group.topics as topic (topic.key)}
					<h3>{topic.label}</h3>
					{#each topic.items as item (item.preference_id)}
						{#if editing === item.preference_id}
							{@render form(false)}
						{:else}
							<article class="card item" data-testid="profile-item" data-item-id={item.preference_id}>
								<div class="line">
									<span class="badge" data-polarity={item.polarity}>{POLARITY_LABEL[item.polarity]}</span>
									<span class="strength" title={`Strength ${item.strength} of 3`} aria-label={`Strength ${item.strength} of 3`}>
										{'●'.repeat(item.strength)}{'○'.repeat(3 - item.strength)}
									</span>
									{#if item.locked}<span class="badge" title="The journal does not change this item." data-testid="locked">Locked</span>{/if}
									<span class="muted small">{item.source === 'person' ? 'Added by a person' : 'From the journal'}</span>
								</div>
								<p class="text" data-testid="statement">{item.statement}</p>
								<EvidenceLinks evidence={item.evidence} />
								<div class="actions">
									{#if item.status === 'active'}
										<button onclick={() => startEdit(item)} disabled={busy} data-testid="edit">Edit</button>
										{#if item.locked}
											<button onclick={() => run('Item unlocked.', () => profileApi.action(item.preference_id, 'unlock'))} disabled={busy} data-testid="unlock">
												Unlock
											</button>
										{:else}
											<button onclick={() => run('Item locked.', () => profileApi.action(item.preference_id, 'lock'))} disabled={busy} data-testid="lock">Lock</button>
										{/if}
										<button onclick={() => run('Item rejected.', () => profileApi.action(item.preference_id, 'reject'))} disabled={busy} data-testid="reject">
											Reject
										</button>
										<button onclick={() => startSuggest(item)} disabled={busy} data-testid="suggest">Suggest criterion</button>
									{:else}
										<button onclick={() => run('Item restored.', () => profileApi.action(item.preference_id, 'restore'))} disabled={busy} data-testid="restore">
											Restore
										</button>
									{/if}
								</div>
								{#if suggest && suggest.id === item.preference_id}
									<form class="form suggest" onsubmit={sendSuggest} data-testid="suggest-form">
										<label>
											Label
											<input bind:value={suggest.label} maxlength="60" required />
										</label>
										<div class="grid">
											<label>
												Saved search
												<select bind:value={suggest.search}>
													{#each searches as s (s.id)}<option value={String(s.id)}>{s.name}</option>{/each}
												</select>
											</label>
											<label>
												Visible in
												<select bind:value={suggest.where}>
													{#each PLACES as p (p)}<option value={p}>{p}</option>{/each}
												</select>
											</label>
										</div>
										<div class="actions">
											<button class="primary" type="submit" disabled={busy}>Send</button>
											<button type="button" onclick={() => (suggest = null)}>Cancel</button>
											<Info text="This adds an item to the review list. A photo criterion changes only after you accept it there." />
											<a href={resolve('/data/review')}>Review list</a>
										</div>
									</form>
								{/if}
							</article>
						{/if}
					{/each}
				{/each}
			</section>
		{/each}
	</div>
	{#if !loading && data && data.items.length === 0 && !error}
		<p class="muted" data-testid="no-items">{view === 'active' ? 'No item yet.' : 'No rejected item.'}</p>
	{/if}
	{#if loading}<p class="muted">Loading…</p>{/if}
</main>

<style>
	.head {
		display: flex;
		align-items: center;
		gap: 10px;
		margin-bottom: 12px;
		flex-wrap: wrap;
	}
	.head h1 {
		margin: 0;
	}
	.spacer {
		flex: 1;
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
	.group h2 {
		font-size: 1.15rem;
		margin: 16px 0 4px;
	}
	.group h3 {
		font-size: 0.95rem;
		color: var(--text-2);
		margin: 12px 0 6px;
	}
	.item,
	.form {
		margin-bottom: 10px;
	}
	.line {
		display: flex;
		align-items: center;
		flex-wrap: wrap;
		gap: 8px;
	}
	.badge {
		font-size: 0.75rem;
		border: 1px solid var(--border);
		border-radius: 999px;
		padding: 2px 8px;
	}
	.badge[data-polarity='must'],
	.badge[data-polarity='avoid'] {
		border-color: var(--accent);
		color: var(--accent);
		font-weight: 600;
	}
	.strength {
		letter-spacing: 2px;
		color: var(--text-2);
	}
	.small {
		font-size: 0.85rem;
	}
	.text {
		margin: 8px 0 0;
		white-space: pre-wrap;
		overflow-wrap: anywhere;
	}
	.actions {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 8px;
		margin-top: 10px;
	}
	.form label {
		display: flex;
		flex-direction: column;
		gap: 4px;
		font-size: 0.9rem;
		color: var(--text-2);
	}
	.form textarea,
	.form input,
	.form select {
		width: 100%;
	}
	.grid {
		display: grid;
		grid-template-columns: repeat(2, minmax(0, 1fr));
		gap: 8px;
		margin-top: 8px;
	}
	.suggest {
		border-top: 1px solid var(--border);
		margin-top: 10px;
		padding-top: 10px;
	}
</style>
