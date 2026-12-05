<!--
	Recent changes (PLAN.md sections 4.4 and 7.4 rule 4, work package AUD-01).
	Each change set shows the actor, the origin and the changed tables. One tap undoes a change set.
	Values show as Svelte text. A URL stays plain text (E-9).
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { api, errorText } from '../../../../lib/api';
	import AiMark from '../AiMark.svelte';
	import {
		actionText,
		originLabel,
		valueText,
		when,
		META_FIELDS,
		type AuditRow,
		type ChangeSetRow
	} from '../data';

	let sets = $state<ChangeSetRow[]>([]);
	let next = $state<number | null>(null);
	let loading = $state(false);
	let busyId = $state<number | null>(null);
	let error = $state('');
	let message = $state('');
	let details = $state<Record<number, AuditRow[]>>({});

	onMount(() => load(false));

	async function load(more: boolean) {
		loading = true;
		error = '';
		try {
			const before = more && next ? `&before=${next}` : '';
			const r = await api<{ change_sets: ChangeSetRow[]; next_before: number | null }>(`/api/changes?limit=50${before}`);
			sets = more ? [...sets, ...r.change_sets] : r.change_sets;
			next = r.next_before;
		} catch (err) {
			error = errorText(err);
		} finally {
			loading = false;
		}
	}

	async function toggle(cs: ChangeSetRow) {
		if (details[cs.id]) {
			const copy = { ...details };
			delete copy[cs.id];
			details = copy;
			return;
		}
		try {
			const r = await api<{ changes: AuditRow[] }>(`/api/changes/${cs.id}`);
			details = { ...details, [cs.id]: r.changes };
		} catch (err) {
			error = errorText(err);
		}
	}

	async function undo(cs: ChangeSetRow) {
		busyId = cs.id;
		error = '';
		message = '';
		try {
			const r = await api<{ restored: number }>(`/api/changes/${cs.id}/undo`, { method: 'POST' });
			message = `Change set ${cs.id} is undone. ${r.restored} value(s) restored.`;
			await load(false);
			if (details[cs.id]) {
				const d = await api<{ changes: AuditRow[] }>(`/api/changes/${cs.id}`);
				details = { ...details, [cs.id]: d.changes };
			}
		} catch (err) {
			error = errorText(err);
		} finally {
			busyId = null;
		}
	}
</script>

<svelte:head><title>Recent changes · Scout Guide</title></svelte:head>

<main class="page">
	<h1>Recent changes</h1>
	<p class="muted">
		Each line is one change set: an explorer edit, an accepted review item or a change from Scout AI. Undo restores the
		old values and hides added rows.
	</p>

	{#if message}<p class="note" role="status">{message}</p>{/if}
	{#if error}<p class="error" role="alert">{error}</p>{/if}
	{#if !loading && sets.length === 0}<p class="muted">No change yet.</p>{/if}

	<ul class="sets" data-testid="change-sets">
		{#each sets as cs (cs.id)}
			<li class="card" class:undone={cs.undone_at}>
				<div class="row">
					<div class="who">
						<strong>{cs.actor_label ?? cs.actor}</strong>
						{#if cs.ai}<AiMark kind="changed" />{/if}
						<span class="muted">{originLabel(cs.origin)} · {when(cs.created_at)}</span>
					</div>
					<span class="muted">#{cs.id}</span>
				</div>
				<p class="what">
					{cs.change_count} change{cs.change_count === 1 ? '' : 's'} in
					<span class="mono">{cs.tables.join(', ') || 'no table'}</span>
				</p>
				{#if cs.undone_at}
					<p class="muted small">Undone by {cs.undone_by_label ?? cs.undone_by} {when(cs.undone_at)}</p>
				{/if}
				<div class="actions">
					<button onclick={() => toggle(cs)}>{details[cs.id] ? 'Hide details' : 'Details'}</button>
					{#if cs.can_undo}
						<button class="primary" disabled={busyId !== null} onclick={() => undo(cs)}>Undo</button>
					{/if}
				</div>
				{#if details[cs.id]}
					<ul class="changes">
						{#each details[cs.id].filter((a) => !META_FIELDS.has(a.field ?? '')) as a (a.id)}
							<li>
								<span class="mono">{a.table_name} {a.row_id}</span>
								<strong>{actionText(a)}</strong>
								{#if a.field}
									<span class="mono">{valueText(a.old_value)} → {valueText(a.new_value)}</span>
								{/if}
							</li>
						{/each}
					</ul>
				{/if}
			</li>
		{/each}
	</ul>
	{#if next}<button disabled={loading} onclick={() => load(true)}>Load more</button>{/if}
</main>

<style>
	.sets {
		list-style: none;
		padding: 0;
		margin: 0;
	}
	.undone {
		opacity: 0.7;
	}
	.row {
		display: flex;
		justify-content: space-between;
		gap: 8px;
		align-items: baseline;
	}
	.who {
		display: flex;
		flex-wrap: wrap;
		gap: 6px;
		align-items: baseline;
		min-width: 0;
	}
	.what {
		margin: 6px 0;
		overflow-wrap: anywhere;
	}
	.small {
		font-size: 0.85rem;
	}
	.actions {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
	}
	.changes {
		list-style: none;
		padding: 0;
		margin: 12px 0 0;
		display: flex;
		flex-direction: column;
		gap: 6px;
		font-size: 0.85rem;
	}
	.changes li {
		display: flex;
		flex-wrap: wrap;
		gap: 6px;
		overflow-wrap: anywhere;
	}
</style>
