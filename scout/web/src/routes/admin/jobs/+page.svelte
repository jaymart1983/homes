<!--
	Jobs page (work package L12): the usage panel of each provider and the enable switch.
	The data comes from GET /api/jobs/usage. The page sends no request to a data source.
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { api, errorText } from '../../../lib/api';
	import UsagePanel from '../../../lib/jobs/UsagePanel.svelte';
	import type { ProviderUsage, UsageResponse } from '../../../lib/jobs/types';
	import { session } from '../../../lib/session.svelte';

	let data = $state<UsageResponse | null>(null);
	let error = $state('');
	let loading = $state(false);

	const isAdmin = $derived(session.user?.role === 'admin');

	async function load() {
		loading = true;
		error = '';
		try {
			data = await api<UsageResponse>('/api/jobs/usage');
		} catch (err) {
			error = errorText(err);
		} finally {
			loading = false;
		}
	}

	function replace(next: ProviderUsage) {
		if (!data) return;
		data.providers = data.providers.map((p) => (p.key === next.key ? next : p));
	}

	onMount(load);
</script>

<svelte:head><title>Jobs · Scout Guide</title></svelte:head>

<main class="page">
	<div class="title">
		<h1>Jobs</h1>
		<button onclick={load} disabled={loading} data-testid="reload">{loading ? 'Loading' : 'Reload'}</button>
	</div>

	{#if error}<p class="error" role="alert">{error}</p>{/if}

	{#if data}
		<p class="muted">Counts use the calendar day in {data.timezone} time. Today: {data.day ?? 'unknown'}.</p>
		{#if data.global_pause}
			<p class="note" data-testid="global-pause">
				The global pause is on. No provider sends a request. The owner turns it off before the first live run
				(runbook worker.md).
			</p>
		{/if}
		{#each data.providers as p (p.key)}
			<UsagePanel provider={p} globalPause={data.global_pause} canSwitch={isAdmin} onchange={replace} />
		{/each}
		{#if !data.providers.length}
			<p class="muted">No provider exists.</p>
		{/if}
	{:else if loading}
		<p class="muted">Loading the usage data.</p>
	{/if}
</main>

<style>
	.title {
		display: flex;
		justify-content: space-between;
		align-items: center;
		gap: 12px;
	}
</style>
