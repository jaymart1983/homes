<!-- Files on the map (AIR-PLAN 3.2 and S4, round 4 layout of the owner, 2026-11-17). Owner: stream S4 (Files).
	- A tab on the right edge opens the File tiles column at the far right. The tiles stay while Files is open.
	- A click on a tile opens the File to the left of the tiles (FileView, mode panel). The tile is highlighted.
	- Expand shows the File over the map: AiF, the File and the tiles side by side (mode wide). The same
	  FileView stays mounted, so the File keeps its scroll position and AiF its thread.
	- Phone: the tiles are a bottom sheet. The File is full screen.
	?file=<id> opens a File on load. -->
<script lang="ts">
	import { onMount } from 'svelte';
	import { notify } from '../notify/notify.svelte';
	import { filesStore } from './files.svelte';
	import FileTiles from './FileTiles.svelte';
	import FileView from './FileView.svelte';

	/** The width of the tile column in pixels. */
	const TILES_W = 300;
	/** The width of the File panel in pixels. */
	const FILE_W = 480;

	onMount(() => {
		filesStore.fromLocation();
		const stop = notify.start();
		return () => stop();
	});

	// The width of the Files parts at the right edge of the map. Map panels keep clear of it.
	$effect(() => {
		const w = !filesStore.drawerOpen ? 44 : filesStore.openId !== null ? TILES_W + FILE_W : TILES_W;
		document.documentElement.style.setProperty('--files-w', `${w}px`);
		document.documentElement.style.setProperty('--tiles-w', `${TILES_W}px`);
	});

	async function closeFile(): Promise<void> {
		filesStore.close();
	}
</script>

{#snippet tiles()}
	<FileTiles activeId={filesStore.openId} onopen={(id) => filesStore.open(id)} onclose={() => filesStore.minimize()} />
{/snippet}

<div class="files-root" data-testid="files-drawer" data-open-file={filesStore.openId ?? ''}>
	{#if !filesStore.drawerOpen}
		<button type="button" class="tab" data-testid="files-tab" aria-label="Open Files" onclick={() => (filesStore.drawerOpen = true)}>
			Files
			{#if notify.unread > 0}<span class="badge" data-testid="files-badge">{notify.unread}</span>{/if}
		</button>
	{:else if !(filesStore.expanded && filesStore.openId !== null)}
		<div class="column" data-testid="files-column">{@render tiles()}</div>
	{/if}
	{#if filesStore.drawerOpen && filesStore.openId !== null}
		{#key filesStore.openId}
			<FileView
				id={filesStore.openId}
				mode={filesStore.expanded ? 'wide' : 'panel'}
				tiles={filesStore.expanded ? tiles : undefined}
				onclose={() => void closeFile()}
				onexpand={() => (filesStore.expanded = !filesStore.expanded)}
			/>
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
	.column {
		position: absolute;
		z-index: 12;
		top: 0;
		right: 0;
		bottom: 0;
		width: min(var(--tiles-w, 300px), 100%);
		border-left: 1px solid var(--border);
		box-shadow: var(--shadow);
		display: flex;
		flex-direction: column;
		animation: slide-in 0.2s ease-out;
		/* The Profile button sits at the top right corner of the map. */
		padding-top: calc(var(--shell-corner) - 10px);
		background: var(--surface);
	}
	@keyframes slide-in {
		from {
			transform: translateX(32px);
			opacity: 0.6;
		}
	}
	@media (prefers-reduced-motion: reduce) {
		.column {
			animation: none;
		}
	}
	@media (max-width: 700px) {
		.tab {
			top: auto;
			bottom: calc(12px + var(--safe-bottom));
			transform: none;
			writing-mode: horizontal-tb;
			padding: 8px 14px;
		}
		.column {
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
