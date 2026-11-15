<!--
	Panel content for a click on "Plan notes" pins (subsystem-shared-chat.md 7.4). Each row shows the person,
	the AI client, the date and the title, and opens the note in the Plan tab. Note text is shown as text.
-->
<script lang="ts">
	import { STANCE_LABEL } from './api';
	import type { PinProps } from './types';

	let { notes }: { notes: PinProps[] } = $props();
</script>

<p class="kind">Plan notes · {notes.length}</p>
<h2>{notes[0]?.pin_name ?? 'Scouting plan'}</h2>
<ul class="pins" data-testid="plan-pins">
	{#each notes as n (n.note_id)}
		<li data-note-id={n.note_id}>
			<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
			<a href={`/plan?note=${n.note_id}`} class="title">{n.title}</a>
			<p class="muted small">
				{n.person} · {n.client_label} · {n.date}{n.stance ? ` · ${STANCE_LABEL[n.stance] ?? n.stance}` : ''}{n.ai_saved
					? ' · AI saved'
					: ''}
			</p>
		</li>
	{/each}
</ul>

<style>
	.kind {
		color: var(--text-2);
		font-size: 0.85rem;
		margin: 0 0 4px;
	}
	h2 {
		padding-right: 40px;
		overflow-wrap: anywhere;
	}
	.pins {
		list-style: none;
		padding: 0;
		margin: 0;
	}
	.pins li {
		border-top: 1px solid var(--border);
		padding: 8px 0;
	}
	.title {
		display: inline-block;
		min-height: 32px;
		color: var(--text);
		font-weight: 600;
		text-decoration: none;
		overflow-wrap: anywhere;
	}
	.small {
		font-size: 0.85rem;
		margin: 0;
	}
</style>
