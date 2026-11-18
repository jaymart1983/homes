<!-- The Files drawer at the right edge of the map (AIR-PLAN 3.2 and S4). Owner: stream S4 (Files).
	Desktop: a tab on the right edge opens a panel of about 340 px. Phone: a bottom sheet.
	A tile opens the File over the drawer (FileView). ?file=<id> opens a File on load. -->
<script lang="ts">
	import { onMount } from 'svelte';
	import { errorText } from '../api';
	import InfoTip from '../admin/InfoTip.svelte';
	import { notify } from '../notify/notify.svelte';
	import { createFile, FILE_KINDS, KIND_LABEL, listFiles, MAX_TITLE, type FileKind, type FileTile } from './api';
	import { filesStore } from './files.svelte';
	import FileView from './FileView.svelte';

	let tiles = $state<FileTile[]>([]);
	let q = $state('');
	let loading = $state(false);
	let error = $state('');
	let creating = $state(false);
	let newTitle = $state('');
	let newKind = $state<FileKind>('house');
	let busy = $state(false);
	let searchTimer: ReturnType<typeof setTimeout> | null = null;

	async function load(): Promise<void> {
		loading = true;
		try {
			tiles = (await listFiles(q)).files;
			error = '';
		} catch (err) {
			error = errorText(err);
		} finally {
			loading = false;
		}
	}

	onMount(() => {
		filesStore.fromLocation();
		const stop = notify.start();
		return () => {
			stop();
			if (searchTimer) clearTimeout(searchTimer);
		};
	});

	// The width of the Files drawer at the right edge of the map. Map panels keep clear of it.
	$effect(() => {
		const w = !filesStore.drawerOpen ? 44 : filesStore.openId !== null ? 480 : 340;
		document.documentElement.style.setProperty('--files-w', `${w}px`);
	});

	// Reload the tiles when the drawer opens and on each filesStore.refresh().
	$effect(() => {
		void filesStore.version;
		if (filesStore.drawerOpen) void load();
	});

	function onSearch(): void {
		if (searchTimer) clearTimeout(searchTimer);
		searchTimer = setTimeout(() => void load(), 250);
	}

	async function create(e: SubmitEvent): Promise<void> {
		e.preventDefault();
		const title = newTitle.trim();
		if (!title) return;
		busy = true;
		try {
			const { file } = await createFile(title, newKind);
			creating = false;
			newTitle = '';
			filesStore.open(file.id);
			filesStore.refresh();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}
</script>

<div class="files-root" data-testid="files-drawer" data-open-file={filesStore.openId ?? ''}>
	{#if !filesStore.drawerOpen}
		<button
			type="button"
			class="tab"
			data-testid="files-tab"
			aria-label="Open Files"
			onclick={() => (filesStore.drawerOpen = true)}
		>
			Files
			{#if notify.unread > 0}<span class="badge" data-testid="files-badge">{notify.unread}</span>{/if}
		</button>
	{:else}
		<aside class="drawer" aria-label="Files">
			<header>
				<h2>Files</h2>
				<InfoTip text="Notes on houses and neighborhoods. AiR can write Files too. Changes save automatically." />
				<span class="grow"></span>
				<button type="button" class="icon" aria-label="Close Files" onclick={() => filesStore.minimize()}
					>×</button
				>
			</header>
			<div class="tools">
				<input type="search" placeholder="Search Files" aria-label="Search Files" bind:value={q} oninput={onSearch} />
				<button type="button" class="primary" data-testid="files-new" onclick={() => (creating = !creating)}
					>New File</button
				>
			</div>
			{#if creating}
				<form class="new" onsubmit={create}>
					<input
						aria-label="Title"
						placeholder="Title"
						maxlength={MAX_TITLE}
						bind:value={newTitle}
						data-testid="files-new-title"
					/>
					<select aria-label="Kind" bind:value={newKind}>
						{#each FILE_KINDS as k (k)}<option value={k}>{KIND_LABEL[k]}</option>{/each}
					</select>
					<button type="submit" class="primary" disabled={busy || !newTitle.trim()}>Create</button>
				</form>
			{/if}
			{#if error}<p class="error" role="alert">{error}</p>{/if}
			<ul class="tiles" aria-busy={loading}>
				{#each tiles as t (t.id)}
					<li>
						<button type="button" class="tile" data-testid="file-tile" onclick={() => filesStore.open(t.id)}>
							<span class="top">
								<span class="title">{t.title}</span>
								{#if t.unread}<span class="dot" title="Unread" aria-label="Unread"></span>{/if}
							</span>
							<span class="meta">
								<span class="kind">{KIND_LABEL[t.kind] ?? t.kind}</span>
								{#if t.review?.state === 'open'}<span class="flag" data-testid="review-flag">Review</span>{/if}
								{#if t.status === 'archived'}<span class="kind">Archived</span>{/if}
							</span>
							{#if t.excerpt}<span class="excerpt">{t.excerpt}</span>{/if}
						</button>
					</li>
				{:else}
					{#if !loading}<li class="empty muted">No Files</li>{/if}
				{/each}
			</ul>
		</aside>
	{/if}
	{#if filesStore.drawerOpen}
		<button
			type="button"
			class="fold"
			class:wide={filesStore.openId !== null}
			data-testid="files-collapse"
			aria-label="Collapse Files"
			title="Collapse"
			onclick={() => filesStore.minimize()}
		>
			<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"
				><path d="M6 3l5 5-5 5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" /></svg
			>
		</button>
	{/if}
	{#if filesStore.drawerOpen && filesStore.openId !== null}
		{#key filesStore.openId}
			<FileView id={filesStore.openId} />
		{/key}
	{/if}
</div>

<style>
	.files-root {
		display: contents;
	}
	.tab {
		position: absolute;
		z-index: 12;
		right: calc(8px + var(--safe-right));
		top: 50%;
		transform: translateY(-50%);
		writing-mode: vertical-rl;
		padding: 14px 6px;
		min-height: 0;
		box-shadow: var(--shadow);
		display: flex;
		align-items: center;
		gap: 6px;
		font-weight: 600;
	}
	.badge {
		writing-mode: horizontal-tb;
		background: var(--danger);
		color: #fff;
		border-radius: 999px;
		font-size: 0.75rem;
		min-width: 18px;
		padding: 1px 5px;
		text-align: center;
	}
	.drawer {
		position: absolute;
		z-index: 12;
		top: 0;
		right: 0;
		bottom: 0;
		width: min(340px, 100%);
		background: var(--surface);
		border-left: 1px solid var(--border);
		box-shadow: var(--shadow);
		display: flex;
		flex-direction: column;
		padding: calc(10px + var(--safe-top)) 12px calc(10px + var(--safe-bottom));
		gap: 8px;
	}
	header {
		display: flex;
		align-items: center;
		gap: 6px;
	}
	h2 {
		margin: 0;
		font-size: 1.15rem;
	}
	.grow {
		flex: 1;
	}
	.icon {
		min-height: 36px;
		width: 36px;
		padding: 0;
		font-size: 1.3rem;
		line-height: 1;
	}
	.tools,
	.new {
		display: flex;
		gap: 6px;
	}
	.tools input {
		flex: 1;
	}
	.tools button,
	.new button {
		white-space: nowrap;
	}
	.new {
		flex-wrap: wrap;
	}
	.new input {
		flex: 1 1 100%;
	}
	.new select {
		flex: 1;
		width: auto;
	}
	.error {
		color: var(--danger);
		margin: 0;
		font-size: 0.9rem;
	}
	.tiles {
		list-style: none;
		margin: 0;
		padding: 0;
		overflow-y: auto;
		flex: 1;
		display: grid;
		gap: 8px;
		align-content: start;
	}
	.tile {
		width: 100%;
		text-align: left;
		display: flex;
		flex-direction: column;
		gap: 4px;
		padding: 10px 12px;
		height: auto;
	}
	.top {
		display: flex;
		align-items: center;
		gap: 6px;
	}
	.title {
		font-weight: 600;
		flex: 1;
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}
	.dot {
		width: 9px;
		height: 9px;
		border-radius: 50%;
		background: var(--accent);
		flex: none;
	}
	.meta {
		display: flex;
		gap: 6px;
		font-size: 0.8rem;
	}
	.kind {
		color: var(--text-2);
	}
	.flag {
		color: var(--warn-text);
		background: var(--warn-bg);
		border-radius: 6px;
		padding: 0 6px;
	}
	.excerpt {
		font-size: 0.85rem;
		color: var(--text-2);
		display: -webkit-box;
		-webkit-line-clamp: 2;
		line-clamp: 2;
		-webkit-box-orient: vertical;
		overflow: hidden;
	}
	.empty {
		padding: 12px 4px;
	}
	.fold {
		position: absolute;
		z-index: 14;
		top: 50%;
		right: calc(min(340px, 100%) - 14px);
		transform: translateY(-50%);
		width: 28px;
		height: 28px;
		min-height: 28px;
		padding: 0;
		border-radius: 50%;
		display: grid;
		place-items: center;
		background: var(--surface);
		color: var(--text-2);
		border: 1px solid var(--border);
		box-shadow: var(--shadow);
	}
	.fold.wide {
		right: calc(min(480px, 100%) - 14px);
	}
	.fold:hover {
		color: var(--accent);
		border-color: var(--accent);
	}
	@media (max-width: 700px) {
		.fold {
			display: none;
		}
		.tab {
			top: auto;
			bottom: calc(12px + var(--safe-bottom));
			transform: none;
			writing-mode: horizontal-tb;
			padding: 8px 14px;
		}
		.drawer {
			top: auto;
			left: 0;
			width: 100%;
			height: min(70vh, 560px);
			border-left: none;
			border-top: 1px solid var(--border);
			border-radius: 16px 16px 0 0;
		}
	}
</style>
