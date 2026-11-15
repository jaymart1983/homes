<!--
	One Scouting plan note (subsystem-shared-chat.md 7.3): title, text, person, AI client, date, links as chips,
	"AI saved" mark. Actions: Show on map, Replace (own notes), Archive (any note) or Restore.
	Note text is data. Svelte escapes each value, so the card never renders note text as HTML.
-->
<script lang="ts">
	import { errorText } from '../api';
	import { KIND_LABEL, STANCE_LABEL, mapHref, planApi } from './api';
	import type { PlanNote } from './types';

	interface Props {
		note: PlanNote;
		topicLabels?: Record<string, string>;
		highlight?: boolean;
		onarchive?: (note: PlanNote) => void;
		onrestore?: (note: PlanNote) => void;
		onreplace?: (note: PlanNote) => void;
	}
	let { note, topicLabels = {}, highlight = false, onarchive, onrestore, onreplace }: Props = $props();

	let fullText = $state<string | null>(null);
	let loadingText = $state(false);
	let textError = $state('');

	const PIN_LINES = 4;
	let pinPreview = $derived((note.pinned_text ?? '').split('\n').slice(0, PIN_LINES).join('\n'));
	let pinCut = $derived(!!note.has_more_text || (note.pinned_text ?? '').split('\n').length > PIN_LINES);
	let href = $derived(mapHref(note));

	async function showAll() {
		loadingText = true;
		textError = '';
		try {
			fullText = (await planApi.note(note.note_id)).note.pinned_text ?? '';
		} catch (err) {
			textError = errorText(err);
		} finally {
			loadingText = false;
		}
	}

	function initial(label: string): string {
		return (label.trim()[0] ?? '?').toUpperCase();
	}
</script>

<article class="card note-card" class:highlight data-testid="note-card" data-note-id={note.note_id} id={`note-${note.note_id}`}>
	<header>
		<span class="client" title={note.client_label} aria-hidden="true" data-client={note.client}>{initial(note.client_label)}</span>
		<div class="who">
			<span class="person" data-testid="note-person">{note.person}</span>
			<span class="muted small">
				<span data-testid="note-client">{note.client_label}</span> ·
				<time datetime={note.created_at} data-testid="note-date">{note.date}</time>
			</span>
		</div>
		{#if note.ai_saved}<span class="badge ai" data-testid="ai-saved">AI saved</span>{/if}
		{#if note.status !== 'active'}<span class="badge">{note.status}</span>{/if}
	</header>

	<h3>{note.title}</h3>
	{#if note.note_text}<p class="text">{note.note_text}</p>{/if}

	{#if note.pinned_text !== undefined}
		<div class="pinned">
			<p class="text">{fullText ?? pinPreview}</p>
			{#if fullText === null && pinCut}
				<button class="link" onclick={showAll} disabled={loadingText}>{loadingText ? 'Loading…' : 'Show all'}</button>
			{/if}
			{#if textError}<p class="error small" role="alert">{textError}</p>{/if}
		</div>
	{/if}

	<ul class="chips" aria-label="Details">
		<li class="chip kind">{KIND_LABEL[note.kind] ?? note.kind}</li>
		{#if note.stance}<li class="chip stance" data-stance={note.stance}>{STANCE_LABEL[note.stance] ?? note.stance}</li>{/if}
		{#each note.links as link (`${link.type}:${link.id}`)}
			<li class="chip link-chip" data-testid="note-link">{link.type}: {link.name ?? link.id}</li>
		{/each}
		{#if note.subject_name}<li class="chip">{note.subject_kind ?? 'subject'}: {note.subject_name}</li>{/if}
		{#each note.topics as t (t)}<li class="chip topic">#{topicLabels[t] ?? t}</li>{/each}
	</ul>

	<div class="actions">
		{#if href}
			<!-- An app-internal link with a query. resolve() takes no query, so the rule does not apply. -->
			<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
			<a class="btn" href={href} data-testid="show-on-map">Show on map</a>
		{/if}
		{#if note.can_replace && onreplace}
			<button onclick={() => onreplace?.(note)}>Replace</button>
		{/if}
		{#if note.status === 'active' && onarchive}
			<button onclick={() => onarchive?.(note)} data-testid="archive">Archive</button>
		{:else if note.status === 'archived' && onrestore}
			<button onclick={() => onrestore?.(note)} data-testid="restore">Restore</button>
		{/if}
	</div>
</article>

<style>
	.note-card {
		margin-bottom: 12px;
	}
	.note-card.highlight {
		border-color: var(--accent);
		box-shadow: 0 0 0 2px var(--accent);
	}
	header {
		display: flex;
		align-items: center;
		gap: 10px;
		margin-bottom: 8px;
		flex-wrap: wrap;
	}
	.client {
		flex: 0 0 32px;
		height: 32px;
		border-radius: 50%;
		display: grid;
		place-items: center;
		font-weight: 700;
		background: var(--surface-2);
		color: var(--text);
	}
	.client[data-client='gemini'] {
		background: #dbe7fd;
		color: #1a4fb5;
	}
	.client[data-client='claude'] {
		background: #f6e0d4;
		color: #8a3b12;
	}
	.who {
		display: flex;
		flex-direction: column;
		min-width: 0;
		flex: 1;
	}
	.person {
		font-weight: 600;
	}
	.small {
		font-size: 0.85rem;
	}
	.badge {
		font-size: 0.75rem;
		border: 1px solid var(--border);
		border-radius: 999px;
		padding: 2px 8px;
		color: var(--text-2);
		text-transform: capitalize;
	}
	.badge.ai {
		border-color: var(--accent);
		color: var(--accent);
		text-transform: none;
	}
	h3 {
		font-size: 1.05rem;
		margin: 0 0 6px;
		overflow-wrap: anywhere;
	}
	.text {
		white-space: pre-wrap;
		overflow-wrap: anywhere;
		margin: 0 0 8px;
	}
	.pinned {
		border-left: 3px solid var(--border);
		padding-left: 10px;
		margin-bottom: 8px;
	}
	.chips {
		list-style: none;
		padding: 0;
		margin: 0 0 8px;
		display: flex;
		flex-wrap: wrap;
		gap: 6px;
	}
	.chip {
		font-size: 0.8rem;
		background: var(--surface-2);
		border-radius: 999px;
		padding: 2px 10px;
		overflow-wrap: anywhere;
	}
	.chip.stance[data-stance='likes'] {
		color: #1f7a3a;
	}
	.chip.stance[data-stance='dislikes'] {
		color: var(--danger);
	}
	.actions {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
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
	button.link {
		border: none;
		background: none;
		color: var(--accent);
		padding: 0;
		min-height: 32px;
	}
	:global(:root[data-theme='dark']) .client[data-client='gemini'],
	:global(:root[data-theme='dark']) .client[data-client='claude'] {
		background: var(--surface-2);
		color: var(--text);
	}
</style>
