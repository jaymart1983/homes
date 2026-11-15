<!--
	Plan > Journal: the Scouting journal (PLAN.md sections 8.2 and 9.4, work package JRN-02).
	- A read-only timeline of the journal entries, newest first. The journal job writes each entry.
	- Each item shows the person, the text and its evidence links.
	- "Pin" on an item uses the pin service of the chat (POST /api/plan/pins) with the post of the entry.
	  The pin writes one Scouting plan note. The title is the item text.
	URL form: ?entry=<id> moves to one entry (the deep link of scout/core/links.py).
	Journal text is AI text. It is data. Svelte escapes each value.
-->
<script lang="ts">
	import { onMount, tick } from 'svelte';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';
	import { errorText } from '../../../lib/api';
	import EvidenceLinks from '../../../lib/plan/EvidenceLinks.svelte';
	import Info from '../../../lib/plan/Info.svelte';
	import {
		LIST_LABEL,
		SUMMARY_LISTS,
		profileApi,
		type JournalEntry,
		type JournalItem,
		type SummaryList
	} from '../../../lib/plan/profile';

	let entries = $state<JournalEntry[]>([]);
	let nextOffset = $state<number | null>(null);
	let kind = $state<'' | 'daily' | 'weekly'>('');
	let loading = $state(true);
	let error = $state('');
	let message = $state('');
	let pinned = $state<Record<string, number>>({});
	let pinning = $state('');
	let focusId = $state<number | null>(null);

	async function load(more = false) {
		loading = true;
		error = '';
		try {
			const res = await profileApi.journal(more ? (nextOffset ?? 0) : 0, kind);
			entries = more ? [...entries, ...res.entries] : res.entries;
			nextOffset = res.next_offset;
		} catch (err) {
			error = errorText(err);
		} finally {
			loading = false;
		}
	}

	function setKind(value: '' | 'daily' | 'weekly') {
		kind = value;
		load();
	}

	function title(e: JournalEntry): string {
		return e.kind === 'weekly' ? `Week in review ${e.period_key}` : e.period_key;
	}

	function isEmpty(e: JournalEntry): boolean {
		return SUMMARY_LISTS.every((name) => e[name].length === 0);
	}

	function changeText(e: JournalEntry): string {
		const c = e.profile_changes;
		const parts: string[] = [];
		if (c.added) parts.push(`${c.added} added`);
		if (c.strengthened) parts.push(`${c.strengthened} stronger`);
		if (c.weakened) parts.push(`${c.weakened} weaker`);
		if (c.superseded) parts.push(`${c.superseded} replaced`);
		if (c.conflicts) parts.push(`${c.conflicts} for review`);
		return parts.join(', ');
	}

	async function pin(e: JournalEntry, list: SummaryList, index: number, item: JournalItem) {
		if (e.message_id === null) return;
		const key = `${e.entry_id}:${list}:${index}`;
		pinning = key;
		message = '';
		try {
			const stance = list === 'likes' ? 'likes' : list === 'dislikes' ? 'dislikes' : null;
			const res = await profileApi.pin(e.message_id, item.text, stance, list === 'open_questions' ? 'question' : 'opinion');
			pinned = { ...pinned, [key]: res.note.note_id };
			message = 'Pinned.';
		} catch (err) {
			message = errorText(err);
		} finally {
			pinning = '';
		}
	}

	onMount(() => {
		const wanted = Number(page.url.searchParams.get('entry'));
		(async () => {
			await load();
			if (Number.isInteger(wanted) && wanted > 0) {
				// Load more pages until the entry is in the list, 5 pages at most.
				for (let i = 0; i < 5 && nextOffset !== null && !entries.some((e) => e.entry_id === wanted); i++) await load(true);
				if (entries.some((e) => e.entry_id === wanted)) {
					focusId = wanted;
					await tick();
					document.getElementById(`entry-${wanted}`)?.scrollIntoView({ block: 'start' });
				}
			}
		})();
	});
</script>

<svelte:head><title>Journal · Scout Guide</title></svelte:head>

<main class="page">
	<div class="head">
		<h1>Scouting journal</h1>
		<Info text="Scout writes one entry for each day with new conversation summaries, notes or marks, and one week in review each Sunday. The journal is read only. Pin an item to keep it in the Scouting plan." />
	</div>

	<div class="toggles" role="group" aria-label="Entry kind">
		<button class="chip" class:on={kind === ''} aria-pressed={kind === ''} onclick={() => setKind('')}>All</button>
		<button class="chip" class:on={kind === 'daily'} aria-pressed={kind === 'daily'} onclick={() => setKind('daily')}>Days</button>
		<button class="chip" class:on={kind === 'weekly'} aria-pressed={kind === 'weekly'} onclick={() => setKind('weekly')}>Weeks</button>
	</div>

	{#if message}<p class="note" role="status" data-testid="journal-message">{message}</p>{/if}
	{#if error}<p class="error" role="alert">{error}</p>{/if}

	<div data-testid="journal-list">
		{#each entries as e (e.entry_id)}
			<article class="card entry" class:highlight={focusId === e.entry_id} id={`entry-${e.entry_id}`} data-testid="journal-entry" data-entry-id={e.entry_id}>
				<header>
					<h2>{title(e)}</h2>
					<span class="badge">{e.kind === 'weekly' ? 'Week' : 'Day'}</span>
				</header>
				{#if isEmpty(e)}<p class="muted">Nothing new.</p>{/if}
				{#each SUMMARY_LISTS as list (list)}
					{#if e[list].length}
						<section aria-label={LIST_LABEL[list]}>
							<h3>{LIST_LABEL[list]}</h3>
							<ul class="items">
								{#each e[list] as item, index (index)}
									{@const key = `${e.entry_id}:${list}:${index}`}
									<li data-testid="journal-item">
										<div class="row">
											<p class="text"><span class="person">{item.person === 'both' ? 'Both' : item.person}:</span> {item.text}</p>
											{#if pinned[key]}
												<!-- An app-internal link with a query. resolve() takes no query, so the rule does not apply. -->
												<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
												<a class="btn" href={`${resolve('/plan')}?note=${pinned[key]}`} data-testid="pinned-link">Pinned</a>
											{:else if e.message_id !== null}
												<button onclick={() => pin(e, list, index, item)} disabled={pinning === key} data-testid="pin">
													{pinning === key ? 'Pinning…' : 'Pin'}
												</button>
											{/if}
										</div>
										<EvidenceLinks evidence={item.evidence} />
									</li>
								{/each}
							</ul>
						</section>
					{/if}
				{/each}
				{#if changeText(e)}
					<p class="muted small">
						Profile changes: {changeText(e)}. <a href={resolve('/plan/profile')}>Open the profile</a>
					</p>
				{/if}
			</article>
		{/each}
	</div>
	{#if !loading && entries.length === 0 && !error}
		<p class="muted" data-testid="no-entries">No entry yet.</p>
	{/if}
	{#if nextOffset !== null}<button onclick={() => load(true)} disabled={loading}>Load more</button>{/if}
	{#if loading}<p class="muted">Loading…</p>{/if}
</main>

<style>
	.head {
		display: flex;
		align-items: center;
		gap: 10px;
		margin-bottom: 12px;
	}
	.head h1 {
		margin: 0;
	}
	.btn {
		display: inline-flex;
		align-items: center;
		min-height: var(--touch);
		padding: 0 16px;
		border-radius: var(--radius);
		border: 1px solid var(--border);
		color: inherit;
		text-decoration: none;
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
	.entry {
		margin-bottom: 12px;
	}
	.entry.highlight {
		border-color: var(--accent);
		box-shadow: 0 0 0 2px var(--accent);
	}
	header {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: 10px;
	}
	h2 {
		font-size: 1.1rem;
		margin: 0;
	}
	h3 {
		font-size: 0.95rem;
		color: var(--text-2);
		margin: 12px 0 4px;
	}
	.badge {
		font-size: 0.75rem;
		border: 1px solid var(--border);
		border-radius: 999px;
		padding: 2px 8px;
	}
	.items {
		list-style: none;
		margin: 0;
		padding: 0;
	}
	.items li {
		padding: 8px 0;
		border-top: 1px solid var(--border);
	}
	.row {
		display: flex;
		align-items: flex-start;
		justify-content: space-between;
		gap: 10px;
	}
	.row button,
	.row .btn {
		flex: 0 0 auto;
	}
	.text {
		margin: 0;
		white-space: pre-wrap;
		overflow-wrap: anywhere;
		min-width: 0;
	}
	.person {
		font-weight: 600;
	}
	.small {
		font-size: 0.85rem;
		margin: 10px 0 0;
	}
</style>
