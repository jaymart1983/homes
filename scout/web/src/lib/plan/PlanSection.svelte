<!--
	"Plan" section of a panel (subsystem-shared-chat.md 7.4): the notes of the context function for one record.
	The listing panel, the place panel and later the area panel use it. Note text is data, shown as text.
-->
<script lang="ts">
	import { errorText } from '../api';
	import { planApi } from './api';
	import type { ContextNote, EntityType, PlanContext } from './types';

	interface Props {
		type: EntityType;
		id: number;
	}
	let { type, id }: Props = $props();

	let ctx = $state<PlanContext | null>(null);
	let error = $state('');

	$effect(() => {
		const t = type;
		const i = id;
		ctx = null;
		error = '';
		const ctrl = new AbortController();
		planApi
			.context(t, i, ctrl.signal)
			.then((r) => (ctx = r))
			.catch((err) => {
				if (!ctrl.signal.aborted) error = errorText(err);
			});
		return () => ctrl.abort();
	});

	let notes = $derived<ContextNote[]>(
		ctx ? [...ctx.notes_from_other_person, ...ctx.notes_from_you].sort((a, b) => a.rank - b.rank) : []
	);
	let addHref = $derived(`/plan?add=${type}:${id}`);
</script>

<section class="plan" aria-label="Plan notes" data-testid="plan-section">
	<h3>Plan</h3>
	{#if error}
		<p class="error small" role="alert">{error}</p>
	{:else if !ctx}
		<p class="muted small">Loading the notes…</p>
	{:else}
		{#if ctx.disagreements.length}
			<ul class="disagree">
				{#each ctx.disagreements as d (`${d.link.type}:${d.link.id}`)}
					<li class="note small" data-testid="plan-disagreement">{d.summary}</li>
				{/each}
			</ul>
		{/if}
		{#if notes.length === 0}
			<p class="muted small">No Scouting plan note matches this {type}.</p>
		{:else}
			<ul class="list">
				{#each notes as n (n.note_id)}
					<li data-testid="plan-section-note" data-note-id={n.note_id}>
						<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
						<a href={`/plan?note=${n.note_id}`} class="line">{n.summary_line}</a>
						{#if n.note_text}<p class="text small">{n.note_text}</p>{/if}
						<p class="muted small why">{n.why_matched}</p>
					</li>
				{/each}
			</ul>
			{#if ctx.notes_matched > notes.length}
				<p class="muted small">{ctx.notes_matched - notes.length} more notes match. Open the Plan tab to see them.</p>
			{/if}
		{/if}
		{#if ctx.household_criteria.length}
			<details>
				<summary class="small">Household criteria ({ctx.household_criteria.length})</summary>
				<ul class="list">
					{#each ctx.household_criteria as c (c.note_id)}<li class="small">{c.summary_line}</li>{/each}
				</ul>
			</details>
		{/if}
	{/if}
	<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
	<a class="add" href={addHref} data-testid="plan-add">Add note</a>
</section>

<style>
	.plan {
		border-top: 1px solid var(--border);
		margin-top: 12px;
		padding-top: 12px;
	}
	h3 {
		font-size: 1rem;
		margin-bottom: 8px;
	}
	.list,
	.disagree {
		list-style: none;
		padding: 0;
		margin: 0 0 8px;
	}
	.list li {
		margin-bottom: 10px;
	}
	.line {
		color: var(--text);
		font-weight: 600;
		text-decoration: none;
		overflow-wrap: anywhere;
	}
	.text {
		margin: 2px 0;
		white-space: pre-wrap;
		overflow-wrap: anywhere;
	}
	.why {
		margin: 2px 0 0;
	}
	.small {
		font-size: 0.85rem;
	}
	.disagree li {
		margin-bottom: 6px;
	}
	.add {
		display: inline-flex;
		align-items: center;
		min-height: var(--touch);
		color: var(--accent);
		text-decoration: none;
		font-weight: 600;
	}
</style>
