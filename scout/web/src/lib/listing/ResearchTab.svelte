<!--
	Research tab of the listing panel (subsystem-ai-agents.md sections 7.2 and 8.4, work package AG-9).
	- The sections come in the fixed order. An empty section shows "Nothing found".
	- A photo item shows its thumbnails from the signed proxy. A gone photo shows "photo removed".
	- A refs key is a link to its panel, not a value.
	- A source on the research allowlist is a link with rel="noopener noreferrer". Each other source shows the
	  host and the URL as plain text with the label "Unverified source".
	- Each item has a "Wrong" toggle. Each text comes from the API as plain text.
-->
<script lang="ts">
	import { errorText } from '../api';
	import { loadResearch, researchAgain, safeHttps, setItemWrong, type ReportItem, type ResearchView } from '../candidates/candidates';
	import { date } from '../format';
	import { loadEvidence, type ProxyPhoto } from '../gallery/evidence';
	import { proxyImage } from './links';
	import { session } from '../session.svelte';
	import { actorOf, listingMarks } from './marks.svelte';
	import { ratingValue } from './ratings';

	interface Props {
		listingId: number;
		/** Open the panel of one context key group, for example "flood". */
		onref?: (panel: string) => void;
	}
	let { listingId, onref }: Props = $props();

	let view = $state<ResearchView | null>(null);
	let photos = $state<ProxyPhoto[]>([]);
	let reportId = $state<number | null>(null);
	let error = $state('');
	let busy = $state(false);
	let nonce = $state(0);
	// Research needs a favorite (design 3.2). Each job starts a cloud session and uses a weekly slot.
	let favorite = $derived(listingMarks.of(listingId).some((m) => m.is_favorite));
	let me = $derived(session.user?.id ?? null);
	/** The rating of the person who is logged in, or null. */
	let mine = $derived(listingMarks.of(listingId).find((m) => actorOf(m) === 'user' && m.user_id === me)?.rating ?? null);
	/** True while a research job waits or runs. */
	let running = $derived(!!view?.status && view.status.code !== 'failed' && view.status.code !== 'ready');

	/**
	 * Owner, 2026-11-18: a listing with no report always offers "Start research". With no favorite, the button
	 * first sets a thumb up ("Like") for this person, so that the server accepts the job. A thumb down blocks it.
	 */
	async function start() {
		if (!favorite) {
			busy = true;
			error = '';
			try {
				await listingMarks.set(listingId, { rating: ratingValue('up', 2) });
			} catch (err) {
				error = errorText(err);
				busy = false;
				return;
			}
			busy = false;
		}
		await again();
	}

	$effect(() => {
		const id = listingId;
		const rid = reportId;
		void nonce;
		error = '';
		const ctrl = new AbortController();
		loadResearch(id, rid, ctrl.signal)
			.then((r) => (view = r))
			.catch((err) => {
				if (!ctrl.signal.aborted) error = errorText(err);
			});
		return () => ctrl.abort();
	});

	// The thumbnails need the signed photo URLs. A listing outside the photo filter has none.
	$effect(() => {
		const id = listingId;
		photos = [];
		const ctrl = new AbortController();
		loadEvidence(id, ctrl.signal)
			.then((r) => (photos = r.photos))
			.catch(() => {});
		return () => ctrl.abort();
	});

	function thumb(seq: number | null): string | null {
		if (seq === null) return null;
		return proxyImage(photos.find((p) => p.seq === seq)?.medium);
	}

	async function again() {
		busy = true;
		error = '';
		try {
			await researchAgain(listingId);
			reportId = null;
			nonce += 1;
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function wrong(item: ReportItem) {
		if (!view?.report) return;
		busy = true;
		error = '';
		try {
			const want = item.my_feedback !== 'wrong';
			const r = await setItemWrong(view.report.report_id, item.key, want);
			item.my_feedback = r.my_feedback;
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}
</script>

<section class="research" data-testid="research-tab">
	{#if error}<p class="error" role="alert">{error}</p>{/if}
	{#if !view}
		{#if !error}<p class="muted">Loading the research…</p>{/if}
	{:else}
		{#if view.status}<p class="status" role="status" data-testid="research-tab-status">{view.status.text}</p>{/if}
		{#if view.agents_paused && view.status && view.status.code !== 'ready'}<p class="muted small" title="The owner paused the cloud agents. Queued jobs wait.">Agents paused</p>{/if}
		{#if !view.report}
			<p class="muted" data-testid="research-none">No report yet.</p>
			<!-- The server refuses research for a listing with no report and no favorite (design 3.2). -->
			{#if favorite || mine === null}
				<button
					class="primary"
					data-testid="research-start"
					title={favorite ? 'Queue a research job' : 'Thumb up (Like), then queue a research job'}
					disabled={busy || running}
					onclick={start}>{favorite ? 'Start research' : 'Thumb up and research'}</button
				>
			{:else}
				<button data-testid="research-start" disabled title="Research needs a thumb up. Your thumb down blocks it.">Start research</button>
			{/if}
		{:else}
			{@const rep = view.report}
			<header class="head">
				<p class="label" data-testid="research-label">{view.label}</p>
				<p class="muted small">{rep.model} · {date(rep.created_at)} · {rep.source_count} sources · photo set {rep.photo_set}</p>
				<div class="menu">
					{#if view.versions.length > 1}
						<label class="small">
							Version
							<select data-testid="research-versions" value={rep.report_id} onchange={(e) => (reportId = Number(e.currentTarget.value))}>
								{#each view.versions as v (v.report_id)}
									<option value={v.report_id}>{date(v.created_at)} ({v.model})</option>
								{/each}
							</select>
						</label>
					{/if}
					<button data-testid="research-again" disabled={busy} onclick={again}>Research again</button>
				</div>
			</header>
			{#each rep.sections as s (s.section)}
				<section data-testid={`section-${s.section}`}>
					<h3>{s.title}</h3>
					{#if s.items.length === 0}
						<p class="muted small">Nothing found</p>
					{:else}
						<ul class="items">
							{#each s.items as item (item.key)}
								<li data-testid="report-item" data-key={item.key}>
									<p class="text">{item.text}</p>
									{#if item.photos.length}
										<div class="thumbs">
											{#each item.photos as p (p.photo_key)}
												{@const src = p.status === 'ok' ? thumb(p.seq) : null}
												{#if src}
													<img {src} alt="Evidence in the listing photos" loading="lazy" referrerpolicy="no-referrer" data-photo-key={p.photo_key} />
												{:else}
													<span class="nophoto" data-photo-key={p.photo_key}>{p.status === 'removed' ? 'photo removed' : 'photo not available'}</span>
												{/if}
											{/each}
										</div>
									{/if}
									{#if item.refs.length}
										<p class="small refs">
											See:
											{#each item.refs as r (r.key)}
												<button class="link" data-testid="ref-link" data-panel={r.panel} onclick={() => onref?.(r.panel)}>{r.label}</button>
											{/each}
										</p>
									{/if}
									{#if item.source}
										{@const href = item.source.link ? safeHttps(item.source.url) : null}
										{#if href}
											<p class="small">
												<!-- An allowlisted outside source. resolve() is for app routes, not for an outside host. -->
												<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
												<a {href} target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer" data-sveltekit-preload-data="off" data-sveltekit-reload data-testid="source-link"
													>{item.source.host}{item.source.accessed ? ` · ${date(item.source.accessed)}` : ''}</a
												>
											</p>
										{:else}
											<p class="small unverified" data-testid="source-plain">
												<span class="tag">Unverified source</span>
												<span>{item.source.host}</span>
												<span class="mono">{item.source.url}</span>
											</p>
										{/if}
									{/if}
									<button class="wrong" class:on={item.my_feedback === 'wrong'} aria-pressed={item.my_feedback === 'wrong'} data-testid="item-wrong" disabled={busy} onclick={() => wrong(item)}>Wrong</button>
								</li>
							{/each}
						</ul>
					{/if}
				</section>
			{/each}
		{/if}
	{/if}
</section>

<style>
	.research {
		margin-top: 12px;
	}
	.status {
		color: var(--accent);
		font-size: 0.9rem;
		margin: 0 0 8px;
	}
	.label {
		background: var(--warn-bg);
		color: var(--warn-text);
		border-radius: var(--radius);
		padding: 8px 10px;
		margin: 0 0 6px;
		font-weight: 600;
	}
	.menu {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
		align-items: center;
		margin: 8px 0;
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
	.text {
		margin: 0 0 4px;
		font-size: 0.95rem;
	}
	.thumbs {
		display: flex;
		flex-wrap: wrap;
		gap: 6px;
		margin: 4px 0;
	}
	.thumbs img,
	.nophoto {
		width: 96px;
		height: 72px;
		object-fit: cover;
		border-radius: 6px;
		background: var(--surface-2);
	}
	.nophoto {
		display: flex;
		align-items: center;
		justify-content: center;
		text-align: center;
		font-size: 0.75rem;
		color: var(--text-2);
	}
	.small {
		font-size: 0.85rem;
		margin: 2px 0;
	}
	.link {
		border: none;
		background: none;
		padding: 0 4px;
		min-height: 0;
		color: var(--accent);
		text-decoration: underline;
		font-size: 0.85rem;
	}
	.unverified {
		display: flex;
		flex-wrap: wrap;
		gap: 6px;
		align-items: baseline;
	}
	.tag {
		border: 1px solid var(--border);
		border-radius: 999px;
		padding: 0 8px;
	}
	.mono {
		font-family: ui-monospace, monospace;
		overflow-wrap: anywhere;
	}
	.wrong {
		min-height: 32px;
		padding: 0 10px;
		font-size: 0.8rem;
		margin-top: 4px;
	}
	.wrong.on {
		background: var(--warn-bg);
		color: var(--warn-text);
		font-weight: 600;
	}
</style>
