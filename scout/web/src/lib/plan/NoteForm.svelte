<!--
	Add note and Replace (subsystem-shared-chat.md 7.3). The server sets the person, the client (Scout app)
	and the origin (typed). A replace keeps the links of the old note when the form sends no link.
	The form has no point. The server keeps the point and the sources of the old note on a replace.
-->
<script lang="ts">
	import { errorText } from '../api';
	import { KIND_LABEL, STANCE_LABEL, planApi } from './api';
	import type { AreaOption, EntityType, NoteDraft, PlanMeta, PlanNote, Stance } from './types';

	interface Props {
		meta: PlanMeta;
		areas: AreaOption[];
		replacing?: PlanNote | null;
		presetLinks?: { type: EntityType; id: number; name: string | null }[];
		onsaved: (note: PlanNote) => void;
		oncancel: () => void;
	}
	let { meta, areas, replacing = null, presetLinks = [], onsaved, oncancel }: Props = $props();

	const TYPED_KINDS = ['opinion', 'fact', 'decision', 'question', 'criterion'];

	function start() {
		const r = replacing;
		return {
			title: r?.title ?? '',
			body: r?.note_text ?? '',
			kind: r && TYPED_KINDS.includes(r.kind) ? r.kind : 'opinion',
			stance: (r?.stance ?? '') as Stance | '',
			topics: [...(r?.topics ?? [])],
			links: (r?.links ?? presetLinks).map((l) => ({ type: l.type, id: l.id, name: l.name })),
			subjectKind: r?.subject_kind ?? '',
			subjectName: r?.subject_name ?? ''
		};
	}
	const init = start();
	let title = $state(init.title);
	let body = $state(init.body);
	let kind = $state(init.kind);
	let stance = $state<Stance | ''>(init.stance);
	let topics = $state<string[]>(init.topics);
	let links = $state(init.links);
	let subjectKind = $state(init.subjectKind);
	let subjectName = $state(init.subjectName);
	let addArea = $state('');
	let saving = $state(false);
	let error = $state('');

	function toggleTopic(key: string) {
		topics = topics.includes(key) ? topics.filter((t) => t !== key) : [...topics, key];
	}

	function addAreaLink() {
		const id = Number(addArea);
		const area = areas.find((a) => a.id === id);
		if (area && !links.some((l) => l.type === 'area' && l.id === id)) {
			links = [...links, { type: 'area', id, name: area.name }];
		}
		addArea = '';
	}

	function removeLink(i: number) {
		links = links.filter((_, j) => j !== i);
	}

	async function save(e: SubmitEvent) {
		e.preventDefault();
		if (!title.trim()) {
			error = 'Write a title.';
			return;
		}
		const draft: NoteDraft = {
			title: title.trim(),
			body,
			kind,
			stance: stance || null,
			topics,
			links: links.map((l) => ({ type: l.type, id: l.id })),
			subject_kind: subjectName.trim() ? subjectKind || 'other' : null,
			subject_name: subjectName.trim() || null
		};
		saving = true;
		error = '';
		try {
			const res = replacing ? await planApi.replace(replacing.note_id, draft) : await planApi.add(draft);
			onsaved(res.note);
		} catch (err) {
			error = errorText(err);
		} finally {
			saving = false;
		}
	}
</script>

<form class="card" onsubmit={save} data-testid="note-form">
	<h2>{replacing ? 'Replace note' : 'Add note'}</h2>
	{#if replacing}<p class="muted small">The old note stays in the history as "superseded".</p>{/if}

	<label for="nf-title">Title</label>
	<input id="nf-title" maxlength="120" bind:value={title} required />

	<label for="nf-body">Text</label>
	<textarea id="nf-body" maxlength="1000" rows="4" bind:value={body}></textarea>

	<div class="row">
		<div>
			<label for="nf-kind">Kind</label>
			<select id="nf-kind" bind:value={kind}>
				{#each TYPED_KINDS as k (k)}<option value={k}>{KIND_LABEL[k]}</option>{/each}
			</select>
		</div>
		<div>
			<label for="nf-stance">Stance</label>
			<select id="nf-stance" bind:value={stance}>
				<option value="">No stance</option>
				{#each meta.stances as s (s)}<option value={s}>{STANCE_LABEL[s]}</option>{/each}
			</select>
		</div>
	</div>

	<fieldset>
		<legend>Topics</legend>
		<div class="topics">
			{#each meta.topics as t (t.key)}
				<button type="button" class="topic" class:on={topics.includes(t.key)} aria-pressed={topics.includes(t.key)} onclick={() => toggleTopic(t.key)}>
					{t.label}
				</button>
			{/each}
		</div>
	</fieldset>

	<fieldset>
		<legend>Links</legend>
		{#if links.length}
			<ul class="links">
				{#each links as l, i (`${l.type}:${l.id}`)}
					<li><span>{l.type}: {l.name ?? l.id}</span> <button type="button" onclick={() => removeLink(i)} aria-label={`Remove link ${l.name ?? l.id}`}>×</button></li>
				{/each}
			</ul>
		{:else if replacing}
			<p class="muted small">No link in the form. The new note keeps the links of the old note.</p>
		{/if}
		<div class="row">
			<select aria-label="Area to link" bind:value={addArea}>
				<option value="">Add an area…</option>
				{#each areas as a (a.id)}<option value={String(a.id)}>{a.name} ({a.kind})</option>{/each}
			</select>
			<button type="button" onclick={addAreaLink} disabled={!addArea}>Add link</button>
		</div>
	</fieldset>

	<div class="row">
		<div>
			<label for="nf-sk">Subject kind</label>
			<select id="nf-sk" bind:value={subjectKind}>
				<option value="">None</option>
				{#each meta.subject_kinds as k (k)}<option value={k}>{k}</option>{/each}
			</select>
		</div>
		<div>
			<label for="nf-sn">Subject name</label>
			<input id="nf-sn" maxlength="120" placeholder="For example Oakwood Elementary" bind:value={subjectName} />
		</div>
	</div>

	{#if error}<p class="error" role="alert">{error}</p>{/if}
	<div class="actions">
		<button class="primary" type="submit" disabled={saving}>{saving ? 'Saving…' : 'Save'}</button>
		<button type="button" onclick={oncancel}>Cancel</button>
	</div>
</form>

<style>
	textarea {
		width: 100%;
		padding: 8px 12px;
		border-radius: var(--radius);
		border: 1px solid var(--border);
		background: var(--surface);
		resize: vertical;
	}
	.row {
		display: grid;
		grid-template-columns: 1fr 1fr;
		gap: 8px;
		align-items: end;
	}
	fieldset {
		border: none;
		padding: 0;
		margin: 12px 0 0;
		min-width: 0;
	}
	legend {
		font-size: 0.9rem;
		color: var(--text-2);
		margin-bottom: 4px;
	}
	.topics {
		display: flex;
		flex-wrap: wrap;
		gap: 6px;
	}
	.topic {
		min-height: 36px;
		border-radius: 999px;
		padding: 0 12px;
		font-size: 0.85rem;
	}
	.topic.on {
		border-color: var(--accent);
		color: var(--accent);
		font-weight: 600;
	}
	.links {
		list-style: none;
		padding: 0;
		margin: 0 0 8px;
	}
	.links li {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: 8px;
		overflow-wrap: anywhere;
	}
	.links button {
		min-width: var(--touch);
		padding: 0;
	}
	.actions {
		display: flex;
		gap: 8px;
		margin-top: 16px;
	}
	.small {
		font-size: 0.85rem;
	}
	@media (max-width: 420px) {
		.row {
			grid-template-columns: 1fr;
		}
	}
</style>
