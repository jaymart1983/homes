<!--
	The File tiles column (round 4, owner 2026-11-17). It shows whenever Files is open: in the map drawer, in the
	expanded File and on the File page. A click on a tile opens the File. The open File is highlighted.
	Each tile has a "⋮" menu with Archive (or Restore) and Delete.
-->
<script lang="ts">
	import { onDestroy } from 'svelte';
	import InfoTip from '../admin/InfoTip.svelte';
	import Menu from '../admin/Menu.svelte';
	import { errorText } from '../api';
	import { createFile, deleteFile, FILE_KINDS, KIND_LABEL, listFiles, MAX_TITLE, patchFile, type FileKind, type FileTile } from './api';
	import { filesStore } from './files.svelte';

	interface Props {
		activeId: number | null;
		onopen: (id: number) => void;
		/** A close button in the header (the map drawer). */
		onclose?: () => void;
	}
	let { activeId, onopen, onclose }: Props = $props();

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

	// Load on start and on each filesStore.refresh().
	$effect(() => {
		void filesStore.version;
		void load();
	});

	onDestroy(() => {
		if (searchTimer) clearTimeout(searchTimer);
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
			onopen(file.id);
			filesStore.refresh();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function act(step: () => Promise<void>): Promise<void> {
		error = '';
		try {
			await step();
			filesStore.refresh();
		} catch (err) {
			error = errorText(err);
		}
	}

	function setStatus(t: FileTile, status: 'active' | 'archived'): void {
		void act(async () => {
			await patchFile(t.id, { version: t.version, status });
		});
	}

	function remove(t: FileTile): void {
		if (!confirm(`Delete the File "${t.title}"?`)) return;
		void act(async () => {
			await deleteFile(t.id);
			if (activeId === t.id) filesStore.close();
		});
	}
</script>

<aside class="tiles-col" aria-label="Files" data-testid="file-tiles">
	<header>
		<h2>Files</h2>
		<InfoTip text="Notes on houses and neighborhoods. AiR and AiF can write Files too. Changes save automatically." />
		<span class="grow"></span>
		{#if onclose}
			<button type="button" class="icon" aria-label="Close Files" data-testid="files-close" onclick={onclose}>×</button>
		{/if}
	</header>
	<div class="tools">
		<input type="search" placeholder="Search Files" aria-label="Search Files" bind:value={q} oninput={onSearch} />
		<button type="button" class="primary" data-testid="files-new" onclick={() => (creating = !creating)}>New</button>
	</div>
	{#if creating}
		<form class="new" onsubmit={create}>
			<input aria-label="Title" placeholder="Title" maxlength={MAX_TITLE} bind:value={newTitle} data-testid="files-new-title" />
			<select aria-label="Kind" bind:value={newKind}>
				{#each FILE_KINDS as k (k)}<option value={k}>{KIND_LABEL[k]}</option>{/each}
			</select>
			<button type="submit" class="primary" disabled={busy || !newTitle.trim()}>Create</button>
		</form>
	{/if}
	{#if error}<p class="error" role="alert">{error}</p>{/if}
	<ul class="tiles" aria-busy={loading}>
		{#each tiles as t (t.id)}
			<li class="item" class:active={t.id === activeId}>
				<button type="button" class="tile" data-testid="file-tile" aria-current={t.id === activeId ? 'true' : undefined} onclick={() => onopen(t.id)}>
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
				<span class="more" data-testid="file-tile-menu">
					<Menu
						label={`More for ${t.title}`}
						buttonClass="kebab"
						items={[
							t.status === 'active' ? { label: 'Archive', run: () => setStatus(t, 'archived') } : { label: 'Restore', run: () => setStatus(t, 'active') },
							{ label: 'Delete', danger: true, run: () => remove(t) }
						]}>⋮</Menu
					>
				</span>
			</li>
		{:else}
			{#if !loading}<li class="empty muted">No Files</li>{/if}
		{/each}
	</ul>
</aside>

<style>
	.tiles-col {
		display: flex;
		flex-direction: column;
		gap: 8px;
		min-height: 0;
		height: 100%;
		padding: calc(10px + var(--safe-top)) 10px calc(10px + var(--safe-bottom));
		background: var(--surface);
	}
	header {
		display: flex;
		align-items: center;
		gap: 6px;
	}
	h2 {
		margin: 0;
		font-size: 1.1rem;
	}
	.grow {
		flex: 1;
	}
	.icon {
		min-height: 34px;
		width: 34px;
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
		min-width: 0;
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
		gap: 6px;
		align-content: start;
	}
	.item {
		position: relative;
	}
	.tile {
		width: 100%;
		text-align: left;
		display: flex;
		flex-direction: column;
		gap: 3px;
		padding: 8px 30px 8px 10px;
		height: auto;
	}
	.item.active .tile {
		border-color: var(--accent);
		box-shadow: inset 3px 0 0 var(--accent);
		background: color-mix(in srgb, var(--accent) 8%, var(--surface));
	}
	.more {
		position: absolute;
		top: 4px;
		right: 2px;
	}
	.more :global(.kebab) {
		min-height: 28px;
		width: 26px;
		padding: 0;
		border: none;
		background: none;
		font-size: 1.1rem;
		color: var(--text-2);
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
		font-size: 0.78rem;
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
		font-size: 0.82rem;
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
</style>
