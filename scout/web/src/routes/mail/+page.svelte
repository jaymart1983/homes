<!-- Mail (design subsystem-mail.md section 9.1): folder list, thread list, search and the "Write" control.
     The page address holds the view: a (own or alerts), box (mailbox ID) and q (search text).
     The page stores no mail data in the browser. -->
<script lang="ts">
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';
	import { errorText } from '../../lib/api';
	import { getMailboxes, getThreads, PAGE_SIZE } from '../../lib/mail/api';
	import FolderList from '../../lib/mail/FolderList.svelte';
	import { setMailBadge, watchMail } from '../../lib/mail/live';
	import ThreadList from '../../lib/mail/ThreadList.svelte';
	import { folderRows, readView, viewQuery, type MailView } from '../../lib/mail/text';
	import type { Mailboxes, ThreadRow } from '../../lib/mail/types';

	const view = $derived(readView(page.url.searchParams));
	const viewKey = $derived(viewQuery(view));

	let boxes = $state<Mailboxes | null>(null);
	let boxError = $state('');
	let threads = $state<ThreadRow[]>([]);
	let total = $state<number | null>(null);
	let listError = $state('');
	let loading = $state(false);
	let loaded = $state(false);
	let foldersOpen = $state(false);
	let searchText = $state('');
	// Only the answer of the newest request changes the list.
	let run = 0;
	let ctl: AbortController | null = null;

	const rows = $derived(folderRows(boxes));
	const currentLabel = $derived.by(() => {
		if (view.q && view.account === 'own') return 'Search';
		const row = rows.find((r) => r.account === view.account && (view.account === 'alerts' || (view.box ? r.id === view.box : r.role === 'inbox')));
		return row?.label ?? 'Inbox';
	});
	// The Drafts folder opens each row in the compose screen.
	const inDrafts = $derived(view.account === 'own' && !view.q && view.box !== null && rows.some((r) => r.account === 'own' && r.role === 'drafts' && r.id === view.box));
	const more = $derived(loaded && !loading && threads.length > 0 && total !== null && threads.length < total);

	async function loadBoxes() {
		try {
			boxes = await getMailboxes();
			boxError = '';
			setMailBadge(boxes?.own?.mailboxes?.find((m) => m.role === 'inbox')?.unread_threads);
		} catch (err) {
			boxError = errorText(err);
		}
	}

	// quiet (M8a): a live event loads the first page again and keeps the old rows on the screen.
	async function loadThreads(v: MailView, position: number, quiet = false) {
		const mine = ++run;
		ctl?.abort();
		ctl = new AbortController();
		loading = true;
		listError = '';
		if (position === 0 && !quiet) {
			threads = [];
			total = null;
			loaded = false;
		}
		try {
			const res = await getThreads({ account: v.account, mailbox: v.box, q: v.q, position }, ctl.signal);
			if (mine !== run) return;
			const next = Array.isArray(res.threads) ? res.threads : [];
			if (position === 0) threads = next;
			else {
				const have = new Set(threads.map((t) => t.email_id));
				threads = [...threads, ...next.filter((t) => !have.has(t.email_id))];
			}
			// An empty page ends the list, also when the total is larger.
			total = next.length === 0 ? threads.length : typeof res.total === 'number' ? res.total : next.length < PAGE_SIZE ? threads.length : threads.length + 1;
			loaded = true;
		} catch (err) {
			if (mine !== run) return;
			listError = errorText(err);
		} finally {
			if (mine === run) loading = false;
		}
	}

	$effect(() => {
		// A new view in the page address loads the first page.
		void viewKey;
		const v = readView(page.url.searchParams);
		searchText = v.q;
		loadThreads(v, 0);
	});

	$effect(() => {
		loadBoxes();
		return () => {
			run++;
			ctl?.abort();
		};
	});

	$effect(() =>
		// M8a: the server tells the screen when the mailbox changed. No timer asks for new mail.
		watchMail(() => {
			loadBoxes();
			if (!loading) loadThreads(readView(page.url.searchParams), 0, true);
		})
	);

	function search(event: SubmitEvent) {
		event.preventDefault();
		const q = searchText.trim();
		// A search covers each folder of the mailbox, without Junk and Trash.
		// eslint-disable-next-line svelte/no-navigation-without-resolve
		goto(`${resolve('/mail')}${viewQuery({ account: view.account, q })}`);
	}

	function clearSearch() {
		searchText = '';
		// eslint-disable-next-line svelte/no-navigation-without-resolve
		goto(`${resolve('/mail')}${viewQuery({ account: view.account })}`);
	}

	function refresh() {
		loadBoxes();
		loadThreads(view, 0);
	}
</script>

<svelte:head><title>Mail · Scout Guide</title></svelte:head>

<main class="page mail">
	<h1>Mail</h1>
	{#if boxError}
		<p class="error" role="alert">{boxError}</p>
	{:else}
		<div class="layout">
			<aside class:open={foldersOpen}>
				<button class="toggle" aria-expanded={foldersOpen} aria-label={`Folders, ${currentLabel}`} onclick={() => (foldersOpen = !foldersOpen)}>
					<span>{currentLabel}</span><span aria-hidden="true">{foldersOpen ? '▴' : '▾'}</span>
				</button>
				<div class="folders">
					<FolderList {rows} {view} onpick={() => (foldersOpen = false)} />
				</div>
			</aside>
			<section aria-label="Threads">
				<form class="bar" role="search" onsubmit={search}>
					<input type="search" aria-label="Search mail" placeholder="Search" maxlength="200" enterkeyhint="search" bind:value={searchText} />
					{#if view.q}
						<button type="button" aria-label="Clear search" title="Clear search" onclick={clearSearch}>✕</button>
					{/if}
					<button type="button" aria-label="Refresh" title="Refresh" onclick={refresh} disabled={loading}>↻</button>
					<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
					<a class="write" href={`${resolve('/mail/compose')}${viewQuery(view)}`} title="Write a new message">Write</a>
				</form>
				{#if listError}
					<p class="error" role="alert">{listError}</p>
				{:else if loaded && threads.length === 0}
					<p class="muted">{view.q ? 'No mail found.' : 'No mail here.'}</p>
				{:else if threads.length > 0}
					<ThreadList {threads} {view} drafts={inDrafts} />
				{:else}
					<p class="muted">Loading…</p>
				{/if}
				{#if more}
					<button class="more" onclick={() => loadThreads(view, threads.length)}>More</button>
				{/if}
			</section>
		</div>
	{/if}
</main>

<style>
	.mail {
		max-width: 1000px;
	}
	.layout {
		display: grid;
		grid-template-columns: minmax(0, 1fr);
		gap: 12px;
	}
	section {
		min-width: 0;
	}
	.toggle {
		display: flex;
		justify-content: space-between;
		align-items: center;
		width: 100%;
		font-weight: 600;
	}
	.folders {
		display: none;
		margin-top: 8px;
		padding: 4px;
		background: var(--surface);
		border: 1px solid var(--border);
		border-radius: var(--radius);
	}
	aside.open .folders {
		display: block;
	}
	.bar {
		display: flex;
		gap: 8px;
		margin-bottom: 12px;
	}
	.bar input {
		flex: 1;
		min-width: 0;
	}
	.bar button {
		flex: none;
		min-width: var(--touch);
		padding: 0;
	}
	.write {
		flex: none;
		display: inline-flex;
		align-items: center;
		min-height: var(--touch);
		padding: 0 14px;
		border-radius: var(--radius);
		background: var(--accent);
		color: var(--accent-text);
		text-decoration: none;
		font-weight: 600;
	}
	.more {
		width: 100%;
		margin-top: 12px;
	}
	@media (min-width: 800px) {
		.layout {
			grid-template-columns: 220px minmax(0, 1fr);
		}
		.toggle {
			display: none;
		}
		.folders {
			display: block;
			margin-top: 0;
		}
	}
</style>
