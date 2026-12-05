<!--
	Settings > AI agents (subsystem-ai-agents.md sections 8.1 and 8.2, work package AG-9).
	The page shows the queue length, the expired count, the last run of each agent with its outcome and a link
	to the session, and the share of "Wrong" for each criterion. The page changes nothing.
	The session URL is a link only when the server says that it is an https URL on claude.ai.
-->
<script lang="ts">
	import { resolve } from '$app/paths';
	import { onMount } from 'svelte';
	import { api, errorText } from '../../../lib/api';

	interface Run {
		run_id: number;
		task: string;
		job_id: number;
		started_at: string | null;
		finished_at: string | null;
		outcome: string | null;
		items_claimed: number;
		items_done: number;
		agent_note: string | null;
		session_url: string | null;
		session_link: boolean;
	}
	interface Status {
		agents_paused: boolean;
		candidates_paused: boolean;
		plan: string;
		queue: { pool: number; claimed: number; expired: number };
		research_week: { used: number; limit: number };
		open_jobs: { job_id: number; kind: string; state: string; origin: string; listing_id: number | null; address: string | null; not_before: string | null }[];
		last_runs: Run[];
		criteria: { criterion_id: number; saved_search_id: number; label: string; importance: string; live: boolean; findings: number; wrong: number; wrong_share: number | null }[];
	}

	const TASK: Record<string, string> = { candidates: 'Candidate search', favorite: 'House research', area: 'Area research' };
	const KIND: Record<string, string> = { candidate_screen: 'Candidate search', favorite_research: 'House research', area_research: 'Area research' };
	const OUTCOME: Record<string, string> = {
		ok: 'OK',
		partial: 'Partial',
		photo_error: 'Photo error',
		stopped: 'Stopped',
		lease_expired: 'Time limit reached',
		error: 'Error'
	};

	let status = $state<Status | null>(null);
	let error = $state('');

	onMount(() => {
		api<Status>('/api/agents/status')
			.then((r) => (status = r))
			.catch((err) => (error = errorText(err)));
	});

	function when(v: string | null): string {
		if (!v) return 'not yet';
		const d = new Date(v);
		return Number.isNaN(d.getTime()) ? v : d.toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
	}

	function sessionHref(r: Run): string | null {
		return r.session_link && r.session_url && r.session_url.startsWith('https://claude.ai/') ? r.session_url : null;
	}

	function percent(v: number | null): string {
		return v === null ? 'no finding' : `${Math.round(v * 100)}%`;
	}
</script>

<svelte:head><title>AI agents · Scout Guide</title></svelte:head>

<main class="page">
	<p><a href={resolve('/settings')}>Settings</a></p>
	<h1>AI agents</h1>
	{#if error}<p class="error" role="alert">{error}</p>{/if}
	{#if !status}
		{#if !error}<p class="muted">Loading the agent status…</p>{/if}
	{:else}
		{#if status.agents_paused}<p class="note" data-testid="agents-paused" title="Queued jobs wait until the owner starts the agents.">Agents paused</p>{/if}
		{#if status.candidates_paused}<p class="note" title="The worker paused the candidate search after failed runs.">Candidate search paused</p>{/if}

		<section class="card" aria-labelledby="queue-h" data-testid="agent-queue">
			<h2 id="queue-h">Queue</h2>
			<dl class="grid">
				<dt>Waiting</dt>
				<dd data-testid="queue-pool">{status.queue.pool}</dd>
				<dt>In a run</dt>
				<dd>{status.queue.claimed}</dd>
				<dt>Expired</dt>
				<dd data-testid="queue-expired">{status.queue.expired}</dd>
				<dt>House research this week</dt>
				<dd>{status.research_week.used} of {status.research_week.limit}</dd>
				<dt>Plan</dt>
				<dd>{status.plan}</dd>
			</dl>
			{#if status.open_jobs.length}
				<h3>Open jobs</h3>
				<ul class="list">
					{#each status.open_jobs as j (j.job_id)}
						<li>{KIND[j.kind] ?? j.kind}{j.address ? `: ${j.address}` : ''} · {j.state} · starts {when(j.not_before)}</li>
					{/each}
				</ul>
			{/if}
		</section>

		<section class="card" aria-labelledby="runs-h" data-testid="agent-runs">
			<h2 id="runs-h">Last run</h2>
			{#each status.last_runs as r (r.run_id)}
				{@const href = sessionHref(r)}
				<div class="run" data-testid="agent-run" data-task={r.task}>
					<p><strong>{TASK[r.task] ?? r.task}</strong> · {when(r.started_at)}</p>
					<p>Outcome: <span data-testid="run-outcome">{r.outcome ? (OUTCOME[r.outcome] ?? r.outcome) : 'In progress'}</span> · {r.items_done} of {r.items_claimed} items</p>
					{#if r.agent_note}<p class="muted small">Agent note (AI text): {r.agent_note}</p>{/if}
					{#if href}
						<!-- The session page of the cloud agent. resolve() is for app routes, not for an outside host. -->
						<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
						<p><a {href} target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer" data-sveltekit-preload-data="off" data-sveltekit-reload data-testid="session-link">Open the session</a></p>
					{:else if r.session_url}
						<p class="small mono" data-testid="session-plain">{r.session_url}</p>
					{/if}
				</div>
			{:else}
				<p class="muted">No run yet.</p>
			{/each}
		</section>

		<section class="card" aria-labelledby="wrong-h" data-testid="agent-accuracy">
			<h2 id="wrong-h">"Wrong" share <span class="info" title="The share of findings of each criterion that a person marked Wrong. This share is the accuracy measure." aria-label="Info">ⓘ</span></h2>
			{#if status.criteria.length === 0}
				<p class="muted">No criterion yet.</p>
			{:else}
				<table>
					<thead><tr><th>Criterion</th><th>Findings</th><th>Wrong</th><th>Share</th></tr></thead>
					<tbody>
						{#each status.criteria as c (c.criterion_id)}
							<tr data-testid="criterion-row">
								<td>{c.label}{c.live ? '' : ' (removed)'}</td>
								<td>{c.findings}</td>
								<td>{c.wrong}</td>
								<td>{percent(c.wrong_share)}</td>
							</tr>
						{/each}
					</tbody>
				</table>
			{/if}
			<p><a href={resolve('/settings/candidates')}>Edit the photo criteria</a></p>
		</section>

		<!-- OPT-RESEARCH: the optional area research task has its own page. -->
		<p><a href={resolve('/settings/agents/research')} data-testid="area-research-link">Area research</a></p>
	{/if}
</main>

<style>
	.grid {
		display: grid;
		grid-template-columns: 1fr max-content;
		gap: 4px 12px;
		margin: 0;
	}
	.grid dt {
		color: var(--text-2);
	}
	.grid dd {
		margin: 0;
		font-weight: 600;
	}
	h3 {
		font-size: 1rem;
		margin: 16px 0 6px;
	}
	.list {
		padding-left: 18px;
		margin: 0;
		font-size: 0.9rem;
	}
	.run {
		border-top: 1px solid var(--border);
		padding: 8px 0;
	}
	.run p {
		margin: 0 0 4px;
	}
	table {
		width: 100%;
		border-collapse: collapse;
		font-size: 0.9rem;
	}
	th,
	td {
		text-align: left;
		padding: 6px 4px;
		border-top: 1px solid var(--border);
	}
	.info {
		font-size: 0.9rem;
		color: var(--text-2);
		cursor: help;
	}
	.small {
		font-size: 0.85rem;
	}
	.mono {
		font-family: ui-monospace, monospace;
		overflow-wrap: anywhere;
	}
</style>
