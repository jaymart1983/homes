<!--
	Deep link /s/<submission id> (DL-01): one send_to_scout submission with its state, the result of each
	item and the notes that it gave. The text from the AI client is data. The page shows it as plain text.
-->
<script lang="ts">
	import { page } from '$app/state';
	import { resolve } from '$app/paths';
	import { onMount } from 'svelte';
	import { api, errorText } from '../../../../lib/api';
	import { date } from '../../../../lib/format';
	import { parseId } from '../../../../lib/links/deeplink';

	interface Item {
		seq: number;
		action: string;
		decision: string;
		result: string | null;
		target_type: string | null;
		target_id: number | null;
		review_item_id: number | null;
		review_state: string | null;
	}
	interface Submission {
		id: number;
		client: string;
		state: string;
		outcome_code: string | null;
		kind_hint: string | null;
		created_at: string;
		processed_at: string | null;
		author_name: string;
		untrusted_summary: string;
		source_count: number;
		items: Item[];
		notes: { id: number; kind: string; title: string }[];
	}

	const STATE_TEXT: Record<string, string> = {
		queued: 'Waiting for Scout AI',
		parsing: 'Scout AI reads it now',
		applied: 'Applied',
		partly_applied: 'Partly applied. Some items wait in the Review list.',
		in_review: 'In the Review list',
		rejected: 'Not applied',
		failed: 'Scout AI could not read it'
	};
	const CLIENT_TEXT: Record<string, string> = { claude: 'Claude', gemini: 'Gemini', mcp_other: 'Other AI app' };

	const id = parseId(page.params.id);
	let sub = $state<Submission | null>(null);
	let error = $state(id === null ? 'This submission link is not valid. Check the link and try again.' : '');
	let hasReview = $derived(Boolean(sub?.items.some((i) => i.review_state === 'open')));

	function itemText(i: Item): string {
		const action = i.action.replaceAll('_', ' ');
		const result = i.result ?? (i.decision === 'review' ? 'review' : i.decision);
		return `${action}: ${result.replaceAll('_', ' ')}`;
	}

	onMount(() => {
		if (id === null) return;
		const ctrl = new AbortController();
		api<{ submission: Submission }>(`/api/links/submission/${id}`, { signal: ctrl.signal })
			.then((r) => (sub = r.submission))
			.catch((err) => {
				if (!ctrl.signal.aborted) error = errorText(err);
			});
		return () => ctrl.abort();
	});
</script>

<svelte:head><title>Submission · Scout Guide</title></svelte:head>

<main class="page">
	<h1>Submission{sub ? ` ${sub.id}` : ''}</h1>
	{#if error}
		<div class="card" role="alert" data-testid="link-error">
			<p>{error}</p>
			<p><a href={resolve('/plan')}>Open the Scouting plan</a></p>
		</div>
	{:else if sub}
		<div class="card" data-testid="submission-view">
			<p data-testid="submission-state"><strong>{STATE_TEXT[sub.state] ?? sub.state}</strong></p>
			<p class="muted">
				From {sub.author_name} through {CLIENT_TEXT[sub.client] ?? sub.client}, {date(sub.created_at)}.
				{sub.source_count} {sub.source_count === 1 ? 'source' : 'sources'}.
			</p>
			{#if sub.items.length}
				<h2>Items</h2>
				<ul data-testid="submission-items">
					{#each sub.items as i (i.seq)}<li>{itemText(i)}</li>{/each}
				</ul>
			{/if}
			{#if sub.notes.length}
				<h2>Notes</h2>
				<ul data-testid="submission-notes">
					{#each sub.notes as n (n.id)}
						<li><a href={resolve('/(links)/n/[id]', { id: String(n.id) })}>{n.title}</a></li>
					{/each}
				</ul>
			{/if}
			{#if hasReview}<p><a href={resolve('/admin/data/review')}>Open the Review list</a></p>{/if}
			<details>
				<summary>Text from the AI app</summary>
				<p class="summary" data-testid="submission-text">{sub.untrusted_summary}</p>
			</details>
		</div>
	{:else}
		<p class="muted" role="status">Opening the submission…</p>
	{/if}
</main>

<style>
	h2 {
		font-size: 1rem;
		margin: 12px 0 4px;
	}
	ul {
		margin: 0;
		padding-left: 20px;
	}
	.summary {
		white-space: pre-wrap;
		overflow-wrap: anywhere;
	}
</style>
