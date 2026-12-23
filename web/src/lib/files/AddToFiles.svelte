<!-- "Add to Files" for a record on the map: a listing, a place, an area or a Saved Area.
	When a File of the record exists, the button says "Open" and opens it. -->
<script lang="ts">
	import { errorText } from '../api';
	import { createFile, fileFor, MAX_TITLE, type FileKind, type FileLink } from './api';
	import { filesStore } from './files.svelte';

	interface Props {
		link: FileLink;
		/** A short title: the address, the place name or the area name. */
		title: string;
		kind: FileKind;
	}
	let { link, title, kind }: Props = $props();

	let fileId = $state<number | null>(null);
	let busy = $state(false);
	let checked = $state(false);
	let error = $state('');

	let key = $derived(JSON.stringify(link));

	$effect(() => {
		void key;
		void filesStore.version;
		let live = true;
		fileFor(link)
			.then((f) => {
				if (!live) return;
				fileId = f?.id ?? null;
				checked = true;
			})
			.catch(() => {
				if (live) checked = true;
			});
		return () => {
			live = false;
		};
	});

	async function act(): Promise<void> {
		if (fileId !== null) {
			filesStore.open(fileId);
			return;
		}
		busy = true;
		error = '';
		try {
			const name = title.trim().slice(0, MAX_TITLE) || 'New File';
			const { file } = await createFile(name, kind, link);
			fileId = file.id;
			filesStore.open(file.id);
			filesStore.refresh();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}
</script>

<button
	type="button"
	class="add-file"
	class:has={fileId !== null}
	data-testid="add-to-files"
	data-state={fileId !== null ? 'open' : 'add'}
	disabled={busy || !checked}
	onclick={act}
	title={error || (fileId !== null ? 'Open the File' : 'Make a File for this')}
>
	<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
		<path d="M4 1.5h5l3 3v10H4z" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round" />
		{#if fileId === null}<path d="M8 7v5M5.5 9.5h5" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" />{/if}
	</svg>
	{fileId !== null ? 'Open File' : 'Add to Files'}
</button>

<style>
	.add-file {
		display: inline-flex;
		align-items: center;
		gap: 6px;
		min-height: 32px;
		padding: 0 12px;
		border-radius: 999px;
		font-size: 0.85rem;
		white-space: nowrap;
	}
	.add-file.has {
		border-color: var(--accent);
		color: var(--accent);
	}
</style>
