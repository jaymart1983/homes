<!--
	Settings > AI agents > Area research (work package OPT-RESEARCH, optional part).
	A person writes one question about an area. A cloud agent researches public web sources and saves one report.
	- The part is off after install. Only the admin sees the switch.
	- The page sends the question to the Scout API only. The worker starts the cloud agent.
	- Each report text is AI text. The page shows it as plain text.
	- A source on the research allowlist is a link with rel="noopener noreferrer". Each other source shows the
	  host and the URL as plain text with the label "Unverified source".
	- The link /settings/agents/research?request=<id> opens one request (push message "Area research ready").
-->
<script lang="ts">
	import { resolve } from '$app/paths';
	import { page } from '$app/state';
	import { onMount } from 'svelte';
	import { errorText } from '../../../../lib/api';
	import { safeHttps } from '../../../../lib/candidates/candidates';
	import { date } from '../../../../lib/format';
	import {
		cancelRequest,
		isOpen,
		loadConfig,
		loadRequest,
		loadRequests,
		requestIdFrom,
		setEnabled,
		startResearch,
		type AreaConfig,
		type AreaRequest
	} from '../../../../lib/research/area';
	import { session } from '../../../../lib/session.svelte';

	const REFRESH_MS = 60_000;

	let config = $state<AreaConfig | null>(null);
	let requests = $state<AreaRequest[]>([]);
	let open = $state<AreaRequest | null>(null);
	let question = $state('');
	let areaId = $state('');
	let error = $state('');
	let busy = $state(false);

	const isAdmin = $derived(session.user?.role === 'admin');
	const anyOpen = $derived(requests.some(isOpen));
	const length = $derived(question.trim().length);
	const canAsk = $derived(!!config && config.enabled && !anyOpen && !busy && length >= config.question.min_chars && length <= config.question.max_chars);

	async function refresh(): Promise<void> {
		[config, requests] = await Promise.all([loadConfig(), loadRequests()]);
		if (open) open = await loadRequest(open.request_id);
	}

	async function run(action: () => Promise<void>): Promise<void> {
		busy = true;
		error = '';
		try {
			await action();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	onMount(() => {
		const first = requestIdFrom(page.url.searchParams.get('request'));
		void run(async () => {
			await refresh();
			if (first !== null) open = await loadRequest(first);
		});
		// The cloud agent needs some minutes. The page reads the status again while a request is open.
		const timer = setInterval(() => {
			if (anyOpen && !busy && document.visibilityState === 'visible') refresh().catch(() => {});
		}, REFRESH_MS);
		return () => clearInterval(timer);
	});

	function toggle(): Promise<void> {
		return run(async () => {
			await setEnabled(!config?.enabled);
			await refresh();
		});
	}

	function ask(event: SubmitEvent): Promise<void> {
		event.preventDefault();
		return run(async () => {
			open = await startResearch(question.trim(), areaId ? Number(areaId) : null);
			question = '';
			await refresh();
		});
	}

	function cancel(r: AreaRequest): Promise<void> {
		return run(async () => {
			await cancelRequest(r.request_id);
			await refresh();
		});
	}

	function show(r: AreaRequest): Promise<void> {
		return run(async () => {
			open = await loadRequest(r.request_id);
		});
	}
</script>

<svelte:head><title>Area research · Scout Guide</title></svelte:head>

<main class="page">
	<p><a href={resolve('/settings/agents')}>AI agents</a></p>
	<h1>
		Area research
		<span class="info" title="Ask one question about an area. A cloud agent reads public web pages and saves a report with its sources. The agent never uses a listing portal." aria-label="Info">ⓘ</span>
	</h1>
	{#if error}<p class="error" role="alert">{error}</p>{/if}
	{#if !config}
		{#if !error}<p class="muted">Loading…</p>{/if}
	{:else}
		<section class="card" aria-labelledby="state-h">
			<h2 id="state-h">Status</h2>
			<dl class="grid">
				<dt>Area research</dt>
				<dd data-testid="area-research-state">{config.enabled ? 'On' : 'Off'}</dd>
				<dt>This week <span class="info" title="The worker starts this many area research runs each week. The next request waits until Monday." aria-label="Info">ⓘ</span></dt>
				<dd>{config.week.used} of {config.week.limit}</dd>
			</dl>
			{#if config.agents_paused}<p class="note" title="The owner paused the cloud agents. Queued requests wait.">Agents paused</p>{/if}
			{#if isAdmin}
				<button data-testid="area-research-switch" disabled={busy} onclick={toggle} title="Turn on only after the cloud task and its trigger token are set up (runbook optional-area-research.md).">{config.enabled ? 'Turn off' : 'Turn on'}</button>
			{/if}
		</section>

		{#if config.enabled}
			<section class="card" aria-labelledby="ask-h">
				<h2 id="ask-h">New question</h2>
				<form onsubmit={ask}>
					<label>
						Area
						<select bind:value={areaId} data-testid="area-research-area">
							<option value="">No area</option>
							{#each config.areas as a (a.id)}
								<option value={String(a.id)}>{a.name}</option>
							{/each}
						</select>
					</label>
					<label>
						Question
						<span class="info" title="Name the place and what you want to know. Do not name a person. One question can wait at a time." aria-label="Info">ⓘ</span>
						<textarea bind:value={question} rows="4" maxlength={config.question.max_chars} data-testid="area-research-question"></textarea>
					</label>
					<p class="muted small">{length} of {config.question.max_chars}</p>
					<button type="submit" disabled={!canAsk} data-testid="area-research-start" title={anyOpen ? 'A research is open. Wait until it is ready, or cancel it.' : ''}>Start research</button>
				</form>
			</section>
		{/if}

		<section class="card" aria-labelledby="list-h">
			<h2 id="list-h">Questions</h2>
			{#each requests as r (r.request_id)}
				<div class="row" data-testid="area-research-row">
					<p class="text">{r.question}</p>
					<p class="muted small">
						{r.area ? `${r.area.name} · ` : ''}{r.requested_by ?? ''}{r.created_at ? ` · ${date(r.created_at)}` : ''}
					</p>
					<p class="small"><span class="status" data-testid="area-research-status" data-code={r.status.code}>{r.status.text}</span></p>
					<div class="menu">
						{#if r.report}<button disabled={busy} onclick={() => show(r)}>Open report</button>{/if}
						{#if r.can_cancel}<button disabled={busy} onclick={() => cancel(r)}>Cancel</button>{/if}
					</div>
				</div>
			{:else}
				<p class="muted">No question yet.</p>
			{/each}
		</section>

		{#if open?.report?.sections}
			{@const rep = open.report}
			<section class="card" aria-labelledby="report-h" data-testid="area-research-report">
				<h2 id="report-h">Report</h2>
				<p class="label">{open.label ?? config.label}</p>
				<p class="text">{open.question}</p>
				<p class="muted small">{rep.model} · {date(rep.created_at)} · {rep.source_count} sources</p>
				{#each rep.sections ?? [] as s (s.section)}
					<section data-testid={`area-section-${s.section}`}>
						<h3>{s.title}</h3>
						{#if s.items.length === 0}
							<p class="muted small">Nothing found</p>
						{:else}
							<ul class="items">
								{#each s.items as item (item.key)}
									<li>
										<p class="text">
											{#if item.n !== null}<span class="num">[{item.n}]</span>{/if}
											{item.text}
											{#each item.refs as ref (ref.key)}<span class="num">[{ref.n}]</span>{/each}
										</p>
										{#if item.source}
											{@const href = item.source.link ? safeHttps(item.source.url) : null}
											{#if href}
												<p class="small">
													<!-- An allowlisted outside source. resolve() is for app routes, not for an outside host. -->
													<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
													<a {href} target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer" data-sveltekit-preload-data="off" data-sveltekit-reload data-testid="area-source-link"
														>{item.source.host}{item.source.accessed ? ` · ${date(item.source.accessed)}` : ''}</a
													>
												</p>
											{:else}
												<p class="small unverified" data-testid="area-source-plain">
													<span class="tag">Unverified source</span>
													<span>{item.source.host}</span>
													<span class="mono">{item.source.url}</span>
												</p>
											{/if}
										{/if}
									</li>
								{/each}
							</ul>
						{/if}
					</section>
				{/each}
			</section>
		{/if}
	{/if}
</main>

<style>
	.grid {
		display: grid;
		grid-template-columns: 1fr max-content;
		gap: 4px 12px;
		margin: 0 0 12px;
	}
	.grid dt {
		color: var(--text-2);
	}
	.grid dd {
		margin: 0;
		font-weight: 600;
	}
	form {
		display: flex;
		flex-direction: column;
		gap: 10px;
	}
	label {
		display: flex;
		flex-direction: column;
		gap: 4px;
	}
	textarea,
	select {
		width: 100%;
		font: inherit;
	}
	.row {
		border-top: 1px solid var(--border);
		padding: 8px 0;
	}
	.row p,
	.items p {
		margin: 0 0 4px;
	}
	.text {
		overflow-wrap: anywhere;
		white-space: pre-wrap;
	}
	.status {
		color: var(--accent);
	}
	.menu {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
	}
	.label {
		background: var(--warn-bg);
		color: var(--warn-text);
		border-radius: var(--radius);
		padding: 8px 10px;
		margin: 0 0 6px;
		font-weight: 600;
	}
	h3 {
		font-size: 1rem;
		margin: 16px 0 6px;
	}
	.items {
		list-style: none;
		padding: 0;
		margin: 0;
	}
	.items li {
		border-top: 1px solid var(--border);
		padding: 8px 0;
	}
	.num {
		color: var(--text-2);
		font-size: 0.85rem;
	}
	.tag {
		font-weight: 600;
	}
	.unverified {
		display: flex;
		flex-wrap: wrap;
		gap: 6px;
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
