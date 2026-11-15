<!--
	The pin sheet (subsystem-shared-chat.md 7.2). A pin writes one Scouting note with the full message text.
	The person can change the title, a short note, the topics and the links before the save.
-->
<script lang="ts">
	import { onMount, untrack } from 'svelte';
	import { errorText } from '../api';
	import { planApi } from '../plan/api';
	import { chatApi } from './api';
	import type { Message } from './types';

	interface Props {
		message: Message;
		onclose: () => void;
		onsaved: () => void;
	}
	let { message, onclose, onsaved }: Props = $props();

	const TITLE_MAX = 120;

	function firstLine(text: string): string {
		const line = text.split('\n').find((l) => l.trim()) ?? '';
		return line.replace(/^[#>*+\-\s]+/, '').trim().slice(0, TITLE_MAX);
	}

	// The sheet opens for one message. It reads the message one time.
	let title = $state(untrack(() => firstLine(message.body)));
	let note = $state('');
	let topics = $state<string[]>([]);
	let links = $state(untrack(() => message.refs.map((r) => ({ ...r, on: true }))));
	let allTopics = $state<{ key: string; label: string }[]>([]);
	let saving = $state(false);
	let error = $state('');

	onMount(() => {
		planApi
			.meta()
			.then((m) => (allTopics = m.topics))
			.catch(() => (allTopics = []));
	});

	function toggleTopic(key: string) {
		topics = topics.includes(key) ? topics.filter((t) => t !== key) : [...topics, key];
	}

	async function save(e: SubmitEvent) {
		e.preventDefault();
		saving = true;
		error = '';
		try {
			await chatApi.pin({
				message_id: message.message_id,
				title: title.trim() || null,
				body: note.trim(),
				topics,
				links: links.filter((l) => l.on).map((l) => ({ type: l.entity_type, id: l.entity_id }))
			});
			onsaved();
		} catch (err) {
			error = errorText(err);
		} finally {
			saving = false;
		}
	}
</script>

<svelte:window onkeydown={(e) => e.key === 'Escape' && onclose()} />

<div class="backdrop" role="presentation" onclick={(e) => e.target === e.currentTarget && onclose()}>
	<form class="sheet" onsubmit={save} aria-label="Pin to the Scouting plan" data-testid="pin-sheet">
		<h2>Pin</h2>
		<label for="pin-title">Title</label>
		<input id="pin-title" bind:value={title} maxlength={TITLE_MAX} data-testid="pin-title" />
		<label for="pin-note">Note</label>
		<textarea id="pin-note" bind:value={note} rows="2" maxlength="1000"></textarea>
		{#if allTopics.length}
			<p class="label">Topics</p>
			<div class="toggles">
				{#each allTopics as t (t.key)}
					<button type="button" class="toggle" class:on={topics.includes(t.key)} aria-pressed={topics.includes(t.key)} onclick={() => toggleTopic(t.key)}>{t.label}</button>
				{/each}
			</div>
		{/if}
		{#if links.length}
			<p class="label">Links</p>
			{#each links as link (`${link.entity_type}:${link.entity_id}`)}
				<label class="check"><input type="checkbox" bind:checked={link.on} /> {link.entity_type}: {link.name ?? link.entity_id}</label>
			{/each}
		{/if}
		{#if error}<p class="error" role="alert">{error}</p>{/if}
		<div class="row">
			<button type="submit" class="primary" disabled={saving} data-testid="pin-save">{saving ? 'Saving…' : 'Pin'}</button>
			<button type="button" onclick={onclose} disabled={saving}>Cancel</button>
		</div>
	</form>
</div>

<style>
	.backdrop {
		position: fixed;
		inset: 0;
		z-index: 40;
		background: rgba(0, 0, 0, 0.4);
		display: flex;
		align-items: flex-end;
		justify-content: center;
	}
	.sheet {
		width: min(100%, 520px);
		max-height: 90%;
		overflow-y: auto;
		background: var(--surface);
		border-radius: var(--radius) var(--radius) 0 0;
		padding: 16px 16px calc(16px + var(--safe-bottom));
		box-shadow: var(--shadow);
	}
	/* The content area is below the bottom bar in the stack order. The sheet ends above the bar. */
	@media (max-width: 799px) {
		.backdrop {
			bottom: calc(var(--nav-h) + var(--safe-bottom));
		}
		.sheet {
			padding-bottom: 16px;
		}
	}
	@media (min-width: 800px) {
		.backdrop {
			align-items: center;
			left: calc(var(--rail-w) + var(--safe-left));
		}
		.sheet {
			border-radius: var(--radius);
		}
	}
	textarea {
		width: 100%;
		border: 1px solid var(--border);
		border-radius: var(--radius);
		padding: 8px 12px;
		background: var(--surface);
	}
	.label {
		font-size: 0.9rem;
		color: var(--text-2);
		margin: 12px 0 4px;
	}
	.toggles {
		display: flex;
		flex-wrap: wrap;
		gap: 6px;
	}
	.toggle {
		min-height: 36px;
		padding: 0 12px;
		border-radius: 999px;
		font-size: 0.85rem;
	}
	.toggle.on {
		background: var(--accent);
		color: var(--accent-text);
		border-color: var(--accent);
	}
	.check {
		display: flex;
		align-items: center;
		gap: 8px;
		margin: 0;
		min-height: var(--touch);
		color: var(--text);
		overflow-wrap: anywhere;
	}
	.check input {
		width: 20px;
		min-height: 20px;
		flex: 0 0 20px;
	}
	.row {
		display: flex;
		gap: 8px;
		margin-top: 16px;
	}
	.error {
		color: var(--danger);
	}
</style>
