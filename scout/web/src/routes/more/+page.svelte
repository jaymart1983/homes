<!-- More: Compare (CMP-01), Data (explorer), Jobs (L12) and Settings. -->
<script lang="ts">
	import { resolve } from '$app/paths';
</script>

<svelte:head><title>More · Scout Guide</title></svelte:head>

<main class="page">
	<h1>More</h1>
	<nav class="list" aria-label="More">
		<a href={resolve('/compare')}>
			<strong>Compare</strong>
			<span class="muted">Southeast Boise next to a Utah area: market, cost, climate and air</span>
		</a>
		<a href={resolve('/data')}>
			<strong>Data</strong>
			<span class="muted">Read-only explorer of the database tables</span>
		</a>
		<a href={resolve('/jobs')}>
			<strong>Jobs</strong>
			<span class="muted">Data providers: credits, forecast, cost, balance, enable switch</span>
		</a>
		<a href={resolve('/settings')}>
			<strong>Settings</strong>
			<span class="muted">Account, authenticator, sessions, theme, basemap</span>
		</a>
	</nav>
</main>

<style>
	.list {
		display: flex;
		flex-direction: column;
		gap: 8px;
	}
	.list a {
		display: flex;
		flex-direction: column;
		gap: 2px;
		min-height: var(--touch);
		padding: 12px 16px;
		background: var(--surface);
		border: 1px solid var(--border);
		border-radius: var(--radius);
		color: var(--text);
		text-decoration: none;
	}
</style>
