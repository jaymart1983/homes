<!--
	Review list (PLAN.md sections 4.4 and 7.4, work package AUD-01).
	Open items with accept and reject. A handler can offer more than one accept choice.
	The summary is text that code wrote from typed values. It shows as Svelte text.
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { resolve } from '$app/paths';
	import { api, errorText } from '../../../../lib/api';
	import { cellText } from '../../../../lib/format';
	import { kindLabel, when, type ReviewItem } from '../data';

	type State = 'open' | 'accepted' | 'rejected';

	let filter = $state<State>('open');
	let items = $state<ReviewItem[]>([]);
	let openCount = $state(0);
	let next = $state<number | null>(null);
	let busyId = $state<number | null>(null);
	let loading = $state(false);
	let error = $state('');
	let done = $state<{ id: number; text: string; changeSet: number | null } | null>(null);

	onMount(() => load(false));

	async function load(more: boolean) {
		loading = true;
		error = '';
		try {
			const before = more && next ? `&before=${next}` : '';
			const r = await api<{ items: ReviewItem[]; open_count: number; next_before: number | null }>(
				`/api/review?state=${filter}&limit=50${before}`
			);
			items = more ? [...items, ...r.items] : r.items;
			openCount = r.open_count;
			next = r.next_before;
		} catch (err) {
			error = errorText(err);
		} finally {
			loading = false;
		}
	}

	function pick(s: State) {
		filter = s;
		done = null;
		load(false);
	}

	async function decide(item: ReviewItem, action: 'accept' | 'reject', choice?: string) {
		busyId = item.id;
		error = '';
		done = null;
		try {
			const r = await api<{ change_set_id?: number | null }>(`/api/review/${item.id}/${action}`, {
				method: 'POST',
				body: action === 'accept' ? { choice: choice ?? null } : undefined
			});
			items = items.filter((i) => i.id !== item.id);
			openCount = Math.max(0, openCount - 1);
			done = {
				id: item.id,
				text: action === 'accept' ? `Item ${item.id} accepted.` : `Item ${item.id} rejected. No data changed.`,
				changeSet: r.change_set_id ?? null
			};
		} catch (err) {
			error = errorText(err);
		} finally {
			busyId = null;
		}
	}

	function refText(refs: Record<string, unknown>): string {
		const parts: string[] = [];
		for (const [k, v] of Object.entries(refs)) {
			if (k === 'handler' || k === 'accepted_choice') continue;
			parts.push(`${k}: ${cellText(v)}`);
		}
		return parts.join(' · ');
	}
</script>

<svelte:head><title>Review list · Scout Guide</title></svelte:head>

<main class="page">
	<h1>Review list</h1>
	<p class="muted">
		Changes that need a person: conflicts, price and status changes, and research requests. Accept applies the change
		as one change set with an undo. Reject changes no data.
	</p>

	<div class="filters" role="group" aria-label="State">
		<button class:primary={filter === 'open'} onclick={() => pick('open')}>Open ({openCount})</button>
		<button class:primary={filter === 'accepted'} onclick={() => pick('accepted')}>Accepted</button>
		<button class:primary={filter === 'rejected'} onclick={() => pick('rejected')}>Rejected</button>
	</div>

	{#if done}
		<p class="note" role="status">
			{done.text}
			{#if done.changeSet}<a href={resolve('/admin/data/changes')}>Undo in Recent changes</a>{/if}
		</p>
	{/if}
	{#if error}<p class="error" role="alert">{error}</p>{/if}

	{#if !loading && items.length === 0}
		<p class="muted" data-testid="review-empty">{filter === 'open' ? 'No open item. Nothing needs a decision.' : 'No item.'}</p>
	{/if}

	<ul class="items" data-testid="review-list">
		{#each items as item (item.id)}
			<li class="card">
				<div class="meta">
					<span class="kind">{kindLabel(item.kind)}</span>
					<span class="muted">#{item.id} · {when(item.created_at)}</span>
				</div>
				<p class="summary">{item.summary}</p>
				{#if refText(item.refs)}<p class="muted refs mono">{refText(item.refs)}</p>{/if}
				{#if item.state === 'open'}
					<div class="actions">
						{#each item.choices as ch (ch.id)}
							<button class="primary" disabled={busyId !== null} onclick={() => decide(item, 'accept', ch.id)}>{ch.label}</button>
						{/each}
						<button disabled={busyId !== null} onclick={() => decide(item, 'reject')}>Reject</button>
					</div>
					{#if !item.has_handler}
						<p class="muted small">Scout cannot apply this item yet. You can reject it.</p>
					{/if}
				{:else}
					<p class="muted small">
						{item.state === 'accepted' ? 'Accepted' : 'Rejected'} by {item.decided_by_label ?? item.decided_by}
						{when(item.decided_at)}
					</p>
				{/if}
			</li>
		{/each}
	</ul>
	{#if next}<button disabled={loading} onclick={() => load(true)}>Load more</button>{/if}
</main>

<style>
	.filters {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
		margin: 12px 0;
	}
	.items {
		list-style: none;
		padding: 0;
		margin: 0;
	}
	.meta {
		display: flex;
		flex-wrap: wrap;
		justify-content: space-between;
		gap: 8px;
		font-size: 0.85rem;
	}
	.kind {
		font-weight: 600;
	}
	.summary {
		margin: 8px 0;
		white-space: pre-wrap;
		overflow-wrap: anywhere;
	}
	.refs {
		font-size: 0.8rem;
	}
	.actions {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
	}
	.small {
		font-size: 0.85rem;
	}
	.note a {
		color: inherit;
		font-weight: 600;
	}
</style>
