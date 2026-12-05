<!-- Feed (PLAN.md section 9.2): tabs New, Candidates, News and Alerts. Phase 1 fills New. AG-9 fills Candidates. -->
<script lang="ts">
	import { onMount } from 'svelte';
	import { api } from '../../lib/api';
	import CandidateInbox from '../../lib/candidates/CandidateInbox.svelte';
	import FeedNew from '../../lib/listing/FeedNew.svelte';

	type Tab = 'new' | 'candidates' | 'news' | 'alerts';
	const TABS: { id: Tab; label: string }[] = [
		{ id: 'new', label: 'New' },
		{ id: 'candidates', label: 'Candidates' },
		{ id: 'news', label: 'News' },
		{ id: 'alerts', label: 'Alerts' }
	];
	let tab = $state<Tab>('new');
	// AG-9: the count of new candidates is the badge of the Candidates tab.
	let newCandidates = $state<number | null>(null);

	onMount(() => {
		api<{ counts: { new: number } }>('/api/candidates/counts')
			.then((r) => (newCandidates = r.counts.new))
			.catch(() => {
				// The tab then shows no badge.
			});
	});
</script>

<svelte:head><title>Feed · Scout Guide</title></svelte:head>

<main class="page">
	<h1>Feed</h1>
	<div class="tabs" role="tablist" aria-label="Feed">
		{#each TABS as t (t.id)}
			<button role="tab" aria-selected={tab === t.id} class:on={tab === t.id} onclick={() => (tab = t.id)}
				>{t.label}{#if t.id === 'candidates' && newCandidates}<span class="badge" data-testid="candidates-badge">{newCandidates}</span>{/if}</button
			>
		{/each}
	</div>
	<div role="tabpanel">
		{#if tab === 'new'}
			<FeedNew />
		{:else if tab === 'candidates'}
			<CandidateInbox oncounts={(c) => (newCandidates = c.new)} />
		{:else if tab === 'news'}
			<div class="card"><p class="muted">The news feed comes in phase 3.</p></div>
		{:else}
			<div class="card"><p class="muted">Alerts come with the alert parser in a later phase.</p></div>
		{/if}
	</div>
</main>

<style>
	.tabs {
		display: flex;
		gap: 4px;
		overflow-x: auto;
		margin-bottom: 12px;
		border-bottom: 1px solid var(--border);
	}
	.tabs button {
		border: none;
		background: none;
		border-radius: 0;
		border-bottom: 3px solid transparent;
		padding: 0 14px;
	}
	.badge {
		margin-left: 6px;
		padding: 0 7px;
		border-radius: 999px;
		background: var(--accent);
		color: var(--accent-text);
		font-size: 0.75rem;
	}
	.tabs button.on {
		border-bottom-color: var(--accent);
		color: var(--accent);
		font-weight: 600;
	}
</style>
