<!--
	Candidate inbox (Feed > Candidates, subsystem-ai-agents.md section 8.1, work package AG-9).
	Lists: New (filters All, Verified, Screen only, Not shown), Weak matches, Favorite, Not for us.
	"Favorite" and "Not for us" write the candidate state and the mark of the person. "Wrong" writes feedback.
-->
<script lang="ts">
	import { errorText } from '../api';
	import { listingMarks } from '../listing/marks.svelte';
	import CandidateCard from './CandidateCard.svelte';
	import {
		loadInbox,
		setFindingWrong,
		setState,
		type CandidateItem,
		type CandidateState,
		type Chip,
		type Counts,
		type ListName,
		type NewFilter
	} from './candidates';
	import EvidenceViewer from './EvidenceViewer.svelte';

	interface Props {
		/** The parent shows the count of the list New as a badge. */
		oncounts?: (counts: Counts) => void;
	}
	let { oncounts }: Props = $props();

	// AGENTS.md section 8: a page has short text. The explanation of a list is a tooltip.
	const LISTS: { id: ListName; label: string; tip?: string }[] = [
		{ id: 'new', label: 'New' },
		{ id: 'weak', label: 'Weak matches', tip: 'Homes that failed a must criterion or got a low score. The AI never rejects a home.' },
		{ id: 'favorite', label: 'Favorite' },
		{ id: 'not_for_us', label: 'Not for us' }
	];
	const FILTERS: { id: NewFilter; label: string }[] = [
		{ id: 'all', label: 'All' },
		{ id: 'verified', label: 'Verified' },
		{ id: 'screen_only', label: 'Screen only' },
		{ id: 'not_shown', label: 'Not shown' }
	];
	const EMPTY: Record<ListName, string> = {
		new: 'No new candidates.',
		weak: 'No weak matches.',
		favorite: 'No favorites.',
		not_for_us: 'None.'
	};

	let list = $state<ListName>('new');
	let filter = $state<NewFilter>('all');
	let items = $state<CandidateItem[]>([]);
	let counts = $state<Counts | null>(null);
	let cursor = $state<string | null>(null);
	let loading = $state(true);
	let busy = $state(false);
	let error = $state('');
	let viewer = $state<{ listingId: number; chip: Chip } | null>(null);
	let nonce = $state(0);

	$effect(() => {
		const which = list;
		const flt = filter;
		void nonce;
		loading = true;
		error = '';
		const ctrl = new AbortController();
		loadInbox(which, flt, null, ctrl.signal)
			.then((r) => {
				items = r.items;
				cursor = r.next_cursor;
				counts = r.counts;
				oncounts?.(r.counts);
				loading = false;
			})
			.catch((err) => {
				if (ctrl.signal.aborted) return;
				error = errorText(err);
				loading = false;
			});
		return () => ctrl.abort();
	});

	async function more() {
		if (!cursor) return;
		busy = true;
		try {
			const r = await loadInbox(list, filter, cursor);
			items = [...items, ...r.items];
			cursor = r.next_cursor;
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function decide(item: CandidateItem, state: CandidateState) {
		busy = true;
		error = '';
		try {
			await setState(item, state);
			// The map reads the marks of both persons. Load them again after a decision.
			listingMarks.load().catch(() => {});
			nonce += 1;
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function wrong(chip: Chip) {
		busy = true;
		error = '';
		try {
			const want = chip.my_feedback !== 'wrong';
			const r = await setFindingWrong(chip.finding_id, want);
			chip.my_feedback = r.my_feedback;
			chip.wrong_count = Math.max(0, chip.wrong_count + (want ? 1 : -1));
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}
</script>

<section data-testid="candidate-inbox">
	<div class="lists" role="tablist" aria-label="Candidate lists">
		{#each LISTS as t (t.id)}
			<button role="tab" aria-selected={list === t.id} class:on={list === t.id} data-testid={`list-${t.id}`} title={t.tip} onclick={() => (list = t.id)}>
				{t.label}{counts ? ` (${counts[t.id]})` : ''}
			</button>
		{/each}
	</div>
	{#if list === 'new'}
		<div class="filters" role="group" aria-label="Filter">
			{#each FILTERS as f (f.id)}
				<button aria-pressed={filter === f.id} class:on={filter === f.id} data-testid={`filter-${f.id}`} onclick={() => (filter = f.id)}>{f.label}</button>
			{/each}
		</div>
	{/if}
	{#if error}<p class="error" role="alert">{error}</p>{/if}
	{#if loading}
		<p class="muted">Loading the candidates…</p>
	{:else if items.length === 0}
		<div class="card"><p class="muted" data-testid="inbox-empty">{EMPTY[list]}</p></div>
	{:else}
		{#each items as item (`${item.listing.id}:${item.saved_search_id}`)}
			<CandidateCard {item} {busy} onstate={(s) => decide(item, s)} onchip={(chip) => (viewer = { listingId: item.listing.id, chip })} onwrong={wrong} />
		{/each}
		{#if cursor}<button disabled={busy} onclick={more}>Show more</button>{/if}
	{/if}
</section>

{#if viewer}
	<EvidenceViewer listingId={viewer.listingId} chip={viewer.chip} onclose={() => (viewer = null)} />
{/if}

<style>
	.lists,
	.filters {
		display: flex;
		flex-wrap: wrap;
		gap: 6px;
		margin-bottom: 10px;
	}
	.lists button,
	.filters button {
		padding: 0 12px;
		border-radius: 999px;
		font-size: 0.9rem;
	}
	button.on {
		border-color: var(--accent);
		color: var(--accent);
		font-weight: 600;
	}
</style>
