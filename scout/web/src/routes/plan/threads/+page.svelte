<!--
	Plan > Threads: the thread list of the shared chat (subsystem-shared-chat.md 7.1, work package CH-8).
	- Each row: title, subject chip, last message, time, unread count.
	- New thread: a title and an optional subject area. ?subject=<type>:<id> sets the subject (a Discuss button).
	- Archive: a swipe to the left on a phone shows the button. A desktop shows it at each row.
	- ?thread=<id> opens that thread. A push link has this form (scout/scout/core/links.py thread_url, CH-10).
	The event stream (CH-3) loads the list again after a new message.
	Message text is data. Svelte escapes each value.
-->
<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';
	import { api, errorText } from '../../../lib/api';
	import { chatApi } from '../../../lib/chat/api';
	import { openEvents, type EventLink } from '../../../lib/chat/events';
	import type { EntityType, Thread } from '../../../lib/chat/types';
	import { parseId } from '../../../lib/links/deeplink';
	import type { AreaOption } from '../../../lib/plan/types';

	const SWIPE_PX = 60;

	let threads = $state<Thread[]>([]);
	let cursor = $state<string | null>(null);
	let archived = $state(false);
	let loading = $state(true);
	let error = $state('');
	let formOpen = $state(false);
	let title = $state('');
	let areaId = $state('');
	let areas = $state<AreaOption[]>([]);
	let creating = $state(false);
	let swiped = $state<number | null>(null);
	let link: EventLink | null = null;
	let reloadTimer: ReturnType<typeof setTimeout> | null = null;
	let touch: { id: number; x: number; y: number } | null = null;

	// ?subject=listing:12 comes from a Discuss button of a panel.
	const subjectParam = /^(area|listing|place|event):([1-9][0-9]{0,15})$/.exec(page.url.searchParams.get('subject') ?? '');
	const linkSubject = subjectParam ? { entity_type: subjectParam[1] as EntityType, entity_id: Number(subjectParam[2]) } : null;

	async function load(more = false) {
		loading = true;
		error = '';
		try {
			const res = await chatApi.threads(archived, more ? cursor : null);
			threads = more ? [...threads, ...res.threads] : res.threads;
			cursor = res.next_cursor;
		} catch (err) {
			error = errorText(err);
		} finally {
			loading = false;
		}
	}

	function reloadSoon() {
		if (reloadTimer) return;
		reloadTimer = setTimeout(() => {
			reloadTimer = null;
			load();
		}, 500);
	}

	onMount(() => {
		const linked = parseId(page.url.searchParams.get('thread'));
		if (linked !== null) {
			goto(resolve('/plan/threads/[id]', { id: String(linked) }), { replaceState: true });
			return;
		}
		load();
		if (linkSubject) {
			formOpen = true;
			title = (page.url.searchParams.get('title') ?? '').slice(0, 80);
		}
		api<{ areas: AreaOption[] }>('/api/areas')
			.then((r) => (areas = r.areas))
			.catch(() => (areas = []));
		link = openEvents(null, {
			onevent: (name) => {
				if (name === 'chat.message' || name === 'chat.done' || name === 'chat.resync' || name === 'chat.read') reloadSoon();
			}
		});
	});

	onDestroy(() => {
		link?.close();
		if (reloadTimer) clearTimeout(reloadTimer);
	});

	async function create(e: SubmitEvent) {
		e.preventDefault();
		const text = title.trim();
		if (!text || creating) return;
		creating = true;
		error = '';
		try {
			const subject = linkSubject ?? (areaId ? { entity_type: 'area' as const, entity_id: Number(areaId) } : null);
			const res = await chatApi.create(text, subject);
			await goto(resolve('/plan/threads/[id]', { id: String(res.thread.thread_id) }));
		} catch (err) {
			error = errorText(err);
			creating = false;
		}
	}

	async function setArchived(t: Thread, value: boolean) {
		error = '';
		try {
			await chatApi.update(t.thread_id, { archived: value });
			threads = threads.filter((x) => x.thread_id !== t.thread_id);
			swiped = null;
		} catch (err) {
			error = errorText(err);
		}
	}

	function showArchived(value: boolean) {
		archived = value;
		threads = [];
		load();
	}

	function when(iso: string | null): string {
		if (!iso) return '';
		const d = new Date(iso);
		const sameDay = d.toDateString() === new Date().toDateString();
		return sameDay ? d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }) : d.toLocaleDateString([], { month: 'short', day: 'numeric' });
	}

	function touchStart(e: TouchEvent, id: number) {
		touch = { id, x: e.touches[0].clientX, y: e.touches[0].clientY };
	}

	function touchMove(e: TouchEvent) {
		if (!touch) return;
		const dx = e.touches[0].clientX - touch.x;
		const dy = e.touches[0].clientY - touch.y;
		if (Math.abs(dy) > Math.abs(dx)) return;
		if (dx < -SWIPE_PX) swiped = touch.id;
		else if (dx > SWIPE_PX && swiped === touch.id) swiped = null;
	}
</script>

<svelte:head><title>Threads · Scout Guide</title></svelte:head>

<main class="page" data-testid="threads-page">
	<div class="top">
		<h1>Threads</h1>
		<button class="primary" onclick={() => (formOpen = !formOpen)} aria-expanded={formOpen} data-testid="new-thread">New thread</button>
	</div>

	{#if formOpen}
		<form class="card" onsubmit={create} data-testid="thread-form">
			<label for="thread-title">Title</label>
			<input id="thread-title" bind:value={title} maxlength="80" required data-testid="thread-title" />
			{#if linkSubject}
				<p class="muted small" data-testid="thread-subject">Subject: {linkSubject.entity_type} {linkSubject.entity_id}</p>
			{:else if areas.length}
				<label for="thread-area">Area</label>
				<select id="thread-area" bind:value={areaId}>
					<option value="">None</option>
					{#each areas as a (a.id)}<option value={String(a.id)}>{a.name}</option>{/each}
				</select>
			{/if}
			<div class="row">
				<button type="submit" class="primary" disabled={creating || !title.trim()} data-testid="thread-create">Create</button>
				<button type="button" onclick={() => (formOpen = false)}>Cancel</button>
			</div>
		</form>
	{/if}

	{#if error}<p class="error" role="alert">{error}</p>{/if}

	<ul class="threads" data-testid="thread-list">
		{#each threads as t (t.thread_id)}
			<li class:swiped={swiped === t.thread_id} ontouchstart={(e) => touchStart(e, t.thread_id)} ontouchmove={touchMove} ontouchend={() => (touch = null)} data-testid="thread-row" data-thread-id={t.thread_id}>
				<a href={resolve('/plan/threads/[id]', { id: String(t.thread_id) })} class="row-link">
					<span class="line">
						<span class="title">{t.title}</span>
						{#if t.unread_count > 0}<span class="unread" data-testid="unread" aria-label={`${t.unread_count} unread`}>{t.unread_count}</span>{/if}
						<time class="muted small" datetime={t.last_message_at ?? t.created_at}>{when(t.last_message_at ?? t.created_at)}</time>
					</span>
					{#if t.subject}<span class="subject" data-testid="thread-subject-chip">{t.subject.entity_type}: {t.subject.name ?? t.subject.entity_id}</span>{/if}
					{#if t.last_message}
						<span class="preview muted" data-testid="preview">{t.last_message.author}: {t.last_message.preview}</span>
					{/if}
				</a>
				<button class="archive" onclick={() => setArchived(t, !archived)} data-testid="archive-thread">{archived ? 'Restore' : 'Archive'}</button>
			</li>
		{/each}
	</ul>

	{#if loading}
		<p class="muted">Loading…</p>
	{:else if !threads.length && !error}
		<p class="muted" data-testid="no-threads">{archived ? 'No archived threads.' : 'No threads.'}</p>
	{/if}
	{#if cursor && !loading}<button onclick={() => load(true)}>More</button>{/if}

	<p class="foot">
		<button class="link" onclick={() => showArchived(!archived)} data-testid="toggle-archived">{archived ? 'Active threads' : 'Archived threads'}</button>
	</p>
</main>

<style>
	.top {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: 12px;
		margin-bottom: 12px;
	}
	.top h1 {
		margin: 0;
	}
	.threads {
		list-style: none;
		padding: 0;
		margin: 0;
	}
	.threads li {
		display: flex;
		align-items: stretch;
		gap: 8px;
		border-bottom: 1px solid var(--border);
		min-width: 0;
	}
	.row-link {
		flex: 1;
		min-width: 0;
		display: flex;
		flex-direction: column;
		gap: 2px;
		padding: 10px 0;
		min-height: var(--touch);
		color: var(--text);
		text-decoration: none;
	}
	.line {
		display: flex;
		align-items: baseline;
		gap: 8px;
		min-width: 0;
	}
	.title {
		font-weight: 600;
		flex: 1;
		min-width: 0;
		overflow-wrap: anywhere;
	}
	.unread {
		flex: 0 0 auto;
		min-width: 22px;
		text-align: center;
		font-size: 0.75rem;
		font-weight: 700;
		border-radius: 999px;
		padding: 2px 6px;
		background: var(--accent);
		color: var(--accent-text);
	}
	.subject {
		align-self: flex-start;
		font-size: 0.8rem;
		background: var(--surface-2);
		border-radius: 999px;
		padding: 2px 10px;
		overflow-wrap: anywhere;
	}
	.preview {
		font-size: 0.9rem;
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}
	.small {
		font-size: 0.8rem;
		white-space: nowrap;
	}
	.archive {
		align-self: center;
		flex: 0 0 auto;
		font-size: 0.85rem;
		padding: 0 12px;
	}
	.row {
		display: flex;
		gap: 8px;
		margin-top: 12px;
	}
	.error {
		color: var(--danger);
	}
	.foot {
		margin-top: 16px;
	}
	button.link {
		border: none;
		background: none;
		color: var(--accent);
		padding: 0;
	}
	/* A phone hides the Archive button until a swipe to the left. */
	@media (hover: none) and (max-width: 799px) {
		.archive {
			display: none;
		}
		.swiped .archive {
			display: block;
		}
	}
</style>
