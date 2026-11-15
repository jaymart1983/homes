<!--
	Evidence links of a journal item or a profile item (work package JRN-02).
	Each link opens the note, the conversation summary, the marked record or the journal entry in the app.
	A label is data. Svelte escapes each value.
-->
<script lang="ts">
	import { appPath, type Evidence } from './profile';

	let { evidence }: { evidence: Evidence[] } = $props();
</script>

{#if evidence.length}
	<ul class="evidence" aria-label="Evidence" data-testid="evidence">
		{#each evidence as ev (ev.id)}
			{@const path = appPath(ev.scout_url)}
			<li>
				{#if path}
					<!-- An app-internal link from the server link builder. resolve() takes no query, so the rule does not apply. -->
					<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
					<a href={path} data-testid="evidence-link" data-evidence={ev.id}>{ev.label}</a>
				{:else}
					<span class="muted" data-evidence={ev.id}>{ev.label}</span>
				{/if}
			</li>
		{/each}
	</ul>
{/if}

<style>
	.evidence {
		list-style: none;
		display: flex;
		flex-wrap: wrap;
		gap: 6px;
		margin: 6px 0 0;
		padding: 0;
		font-size: 0.85rem;
	}
	.evidence li {
		border: 1px solid var(--border);
		border-radius: 999px;
		padding: 2px 10px;
		max-width: 100%;
		overflow-wrap: anywhere;
	}
</style>
