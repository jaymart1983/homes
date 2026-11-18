<!--
	The Notes of a File: one shared scratch pad of blocks (round 4, owner 2026-11-17).
	- Each block belongs to its author. It has the tint of the author and the initials at the top right.
	- A person edits only his or her own blocks. Text after the block of another author starts a new block.
	- Each change saves 800 ms after the last key. An emptied own block is deleted.
-->
<script lang="ts">
	import { onDestroy } from 'svelte';
	import { errorText } from '../api';
	import { addNoteBlock, putNoteBlock, type NoteBlock, type Person } from './api';
	import { authorColor, initials } from './sections';

	interface Props {
		fileId: number;
		blocks: NoteBlock[];
		people: Person[];
		me: number;
	}
	let { fileId, blocks: initial, people, me }: Props = $props();

	const SAVE_MS = 800;

	// The view keeps its own copy. The parent passes the blocks once, on load.
	// svelte-ignore state_referenced_locally
	let blocks = $state<NoteBlock[]>(initial.map((b) => ({ ...b })));
	let draft = $state('');
	let error = $state('');
	let saving = $state(0);
	let creating: Promise<void> | null = null;
	// Plain timers, not state. The view does not read them.
	// eslint-disable-next-line svelte/prefer-svelte-reactivity
	const timers = new Map<number, ReturnType<typeof setTimeout>>();
	let draftTimer: ReturnType<typeof setTimeout> | null = null;

	let persons = $derived(people.map((p) => p.id));
	let last = $derived(blocks.at(-1) ?? null);
	/** The trailing input shows when the last block is not mine (or there is no block). */
	let showDraft = $derived(!last || last.actor !== 'user' || last.author_user_id !== me);

	function nameOf(b: NoteBlock): string {
		if (b.actor === 'air') return 'AiR';
		if (b.actor === 'aif') return 'AiF';
		return people.find((p) => p.id === b.author_user_id)?.display_name ?? 'User';
	}

	function mine(b: NoteBlock): boolean {
		return b.actor === 'user' && b.author_user_id === me;
	}

	async function track(step: () => Promise<void>): Promise<void> {
		saving += 1;
		try {
			await step();
			error = '';
		} catch (err) {
			error = errorText(err);
		} finally {
			saving -= 1;
		}
	}

	function saveBlock(id: number): Promise<void> {
		timers.delete(id);
		const b = blocks.find((x) => x.id === id);
		if (!b) return Promise.resolve();
		const body = b.body;
		return track(async () => {
			const r = await putNoteBlock(fileId, id, body);
			if (r.block === null && !body.trim()) blocks = blocks.filter((x) => x.id !== id);
		});
	}

	function onBlock(id: number): void {
		const t = timers.get(id);
		if (t) clearTimeout(t);
		timers.set(id, setTimeout(() => void saveBlock(id), SAVE_MS));
	}

	function createDraft(): Promise<void> {
		draftTimer = null;
		const body = draft;
		if (!body.trim() || creating) return creating ?? Promise.resolve();
		creating = track(async () => {
			const { block } = await addNoteBlock(fileId, body);
			// Text typed while the request ran stays in the new block.
			const extra = draft.slice(body.length);
			draft = '';
			blocks = [...blocks, { ...block, body: body + extra }];
			if (extra) onBlock(block.id);
		}).finally(() => (creating = null));
		return creating;
	}

	function onDraft(): void {
		if (draftTimer) clearTimeout(draftTimer);
		draftTimer = setTimeout(() => void createDraft(), SAVE_MS);
	}

	/** Save each change now. The File view calls this before it closes. */
	export async function flush(): Promise<void> {
		const ids = [...timers.keys()];
		for (const id of ids) clearTimeout(timers.get(id));
		if (draftTimer) clearTimeout(draftTimer);
		await Promise.allSettled([...ids.map((id) => saveBlock(id)), createDraft()]);
	}

	export function pending(): boolean {
		return saving > 0 || timers.size > 0 || draftTimer !== null;
	}

	onDestroy(() => void flush());

	function grow(e: Event): void {
		const el = e.currentTarget as HTMLTextAreaElement;
		el.style.height = 'auto';
		el.style.height = `${el.scrollHeight + 2}px`;
	}

	function autosize(el: HTMLTextAreaElement): void {
		el.style.height = 'auto';
		el.style.height = `${el.scrollHeight + 2}px`;
	}
</script>

<div class="pad" data-testid="note-blocks">
	{#each blocks as b (b.id)}
		{@const color = authorColor(b.actor, b.author_user_id, persons)}
		<div class="block" style:--author={color} data-testid="note-block" data-author={b.actor === 'user' ? b.author_user_id : b.actor} title={`${nameOf(b)}`}>
			<span class="who" aria-label={nameOf(b)}>{initials(nameOf(b))}</span>
			{#if mine(b)}
				<textarea
					aria-label="My note"
					data-testid="my-note-block"
					rows="1"
					bind:value={b.body}
					oninput={(e) => (grow(e), onBlock(b.id))}
					use:autosize
				></textarea>
			{:else}
				<p class="text">{b.body}</p>
			{/if}
		</div>
	{/each}
	{#if showDraft}
		{@const color = authorColor('user', me, persons)}
		<div class="block draft" style:--author={color}>
			<textarea
				aria-label="Add a note"
				data-testid="my-note"
				placeholder={blocks.length ? 'Add a note' : 'Notes'}
				rows="2"
				bind:value={draft}
				oninput={(e) => (grow(e), onDraft())}
			></textarea>
		</div>
	{/if}
	{#if error}<p class="error" role="alert">{error}</p>{/if}
</div>

<style>
	.pad {
		display: flex;
		flex-direction: column;
		gap: 4px;
	}
	.block {
		position: relative;
		border-radius: 8px;
		background: color-mix(in srgb, var(--author) 12%, transparent);
		border-left: 3px solid var(--author);
		padding: 6px 40px 6px 10px;
	}
	.block.draft {
		background: transparent;
		border: 1px dashed color-mix(in srgb, var(--author) 60%, transparent);
	}
	.who {
		position: absolute;
		top: 4px;
		right: 6px;
		font-size: 0.7rem;
		font-weight: 700;
		color: #fff;
		background: var(--author);
		border-radius: 999px;
		padding: 1px 6px;
		line-height: 1.4;
	}
	.text {
		margin: 0;
		white-space: pre-wrap;
		overflow-wrap: anywhere;
	}
	textarea {
		width: 100%;
		border: none;
		background: transparent;
		padding: 0;
		resize: none;
		min-height: 1.5em;
		font: inherit;
		color: inherit;
		overflow: hidden;
	}
	textarea:focus {
		outline: none;
	}
	.block:focus-within {
		box-shadow: 0 0 0 2px color-mix(in srgb, var(--author) 40%, transparent);
	}
	.error {
		color: var(--danger);
		margin: 0;
		font-size: 0.85rem;
	}
</style>
