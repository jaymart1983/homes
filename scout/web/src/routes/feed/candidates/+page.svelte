<!--
	Feed > Candidates as a page (work package AG-9). MCP results and push messages link to /feed/candidates.
	The Feed page shows the same inbox in its Candidates tab.
-->
<script lang="ts">
	import { resolve } from '$app/paths';
	import CandidateInbox from '../../../lib/candidates/CandidateInbox.svelte';
</script>

<svelte:head><title>Candidates · Scout Guide</title></svelte:head>

<main class="page">
	<h1>Feed</h1>
	<nav class="tabs" aria-label="Feed">
		<a href={resolve('/feed')}>New</a>
		<a href={resolve('/feed/candidates')} aria-current="page" class="on">Candidates</a>
		<a href={resolve('/feed/news')}>News</a>
	</nav>
	<CandidateInbox />
	<p class="muted small"><a href={resolve('/settings/agents')}>AI agent status</a> · <a href={resolve('/settings/candidates')}>Photo criteria</a></p>
</main>

<style>
	.tabs {
		display: flex;
		gap: 4px;
		margin-bottom: 12px;
		border-bottom: 1px solid var(--border);
	}
	.tabs a {
		display: inline-flex;
		align-items: center;
		min-height: var(--touch);
		padding: 0 14px;
		border-bottom: 3px solid transparent;
		color: inherit;
		text-decoration: none;
	}
	.tabs a.on {
		border-bottom-color: var(--accent);
		color: var(--accent);
		font-weight: 600;
	}
	.small {
		font-size: 0.85rem;
	}
</style>
