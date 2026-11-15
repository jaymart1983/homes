<!--
	News feed (work package NEWS-01, proposal-data-first.md 9.5). News is a feed, not a map layer.
	Tiles: title, publisher, time, category. Filters: region, category, text.
	Each value is Svelte text. The page has no raw HTML. A link opens only when it passes the URL scheme check.
	A tile shows no remote image (E-7). It shows a publisher badge instead.
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { resolve } from '$app/paths';
	import { api, errorText } from '../../../lib/api';
	import {
		REGION_LABELS,
		age,
		categoryLabel,
		hostOf,
		initial,
		safeHref,
		type NewsItem,
		type NewsMeta,
		type NewsPage,
		type Region
	} from './news';

	const PAGE = 30;

	let meta = $state<NewsMeta | null>(null);
	let items = $state<NewsItem[]>([]);
	let next = $state<string | null>(null);
	let region = $state<Region | ''>('');
	let category = $state('');
	let q = $state('');
	let showHidden = $state(false);
	let busy = $state(false);
	let error = $state('');
	let timer: ReturnType<typeof setTimeout> | undefined;
	let seq = 0;

	function query(more: boolean): string {
		const parts: [string, string][] = [['limit', String(PAGE)]];
		if (region) parts.push(['region', region]);
		if (category) parts.push(['category', category]);
		if (q.trim()) parts.push(['q', q.trim().slice(0, 100)]);
		if (showHidden) parts.push(['hidden', 'true']);
		if (more && next) parts.push(['cursor', next]);
		return parts.map(([k, v]) => `${k}=${encodeURIComponent(v)}`).join('&');
	}

	async function load(more = false) {
		const mine = ++seq;
		busy = true;
		error = '';
		try {
			const page = await api<NewsPage>(`/api/news?${query(more)}`);
			if (mine !== seq) return;
			items = more ? [...items, ...page.items] : page.items;
			next = page.next_cursor;
		} catch (err) {
			if (mine === seq) error = errorText(err);
		} finally {
			if (mine === seq) busy = false;
		}
	}

	function changed() {
		clearTimeout(timer);
		timer = setTimeout(() => load(false), 250);
	}

	async function toggleHidden(item: NewsItem) {
		error = '';
		try {
			await api(`/api/news/${item.id}/${item.hidden ? 'unhide' : 'hide'}`, { method: 'POST' });
			items = items.filter((i) => i.id !== item.id);
		} catch (err) {
			error = errorText(err);
		}
	}

	async function start() {
		try {
			meta = await api<NewsMeta>('/api/news/meta');
		} catch (err) {
			error = errorText(err);
		}
		await load(false);
	}

	onMount(() => {
		start();
		return () => clearTimeout(timer);
	});
</script>

<svelte:head><title>News · Scout Guide</title></svelte:head>

<main class="page">
	<div class="head">
		<h1>News</h1>
		<a class="sources" href={resolve('/feed/news/sources')}>Sources</a>
	</div>

	<div class="filters" role="search">
		<div class="chips" role="group" aria-label="Region">
			<button class:on={region === ''} aria-pressed={region === ''} onclick={() => ((region = ''), load())}>
				Both
			</button>
			{#each Object.entries(REGION_LABELS) as [key, label] (key)}
				<button
					class:on={region === key}
					aria-pressed={region === key}
					onclick={() => ((region = key as Region), load())}
				>
					{label}
				</button>
			{/each}
		</div>
		<div class="row">
			<select aria-label="Category" bind:value={category} onchange={() => load()}>
				<option value="">All categories</option>
				{#each meta?.categories ?? [] as c (c.key)}
					<option value={c.key}>{categoryLabel(c.key)} ({c.count})</option>
				{/each}
			</select>
			<input type="search" placeholder="Search text" maxlength="100" aria-label="Search text" bind:value={q} oninput={changed} />
		</div>
		<label class="check">
			<input type="checkbox" bind:checked={showHidden} onchange={() => load()} />
			Show hidden tiles
		</label>
	</div>

	{#if error}<p class="error" role="alert">{error}</p>{/if}

	{#if !busy && items.length === 0 && !error}
		<div class="card">
			<p class="muted">
				{showHidden ? 'No hidden tiles.' : 'No news matches the filters. The worker reads the feeds one time each day.'}
			</p>
		</div>
	{/if}

	<ul class="tiles">
		{#each items as item (item.id)}
			{@const href = safeHref(item.url)}
			<li class="tile">
				<div class="badge" aria-hidden="true">{initial(item)}</div>
				<div class="body">
					<div class="meta muted">
						<span>{item.publisher ?? hostOf(item.url)}</span>
						{#if item.published_at}<span>· {age(item.published_at)}</span>{/if}
						<span class="tag">{categoryLabel(item.category)}</span>
						<span class="tag">{REGION_LABELS[item.region]}</span>
					</div>
					{#if href}
						<!-- An outside article link. It passed the URL scheme check. resolve() is for app routes only. -->
						<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
						<a class="title" {href} target="_blank" rel="noopener noreferrer nofollow" referrerpolicy="no-referrer">
							{item.title}
						</a>
					{:else}
						<span class="title">{item.title}</span>
						<span class="muted small">The link failed the URL check. The tile shows no link.</span>
					{/if}
					{#if item.summary}<p class="summary">{item.summary}</p>{/if}
					<div class="actions">
						{#if href}<span class="muted small mono">{hostOf(href)}</span>{/if}
						<button class="small-btn" onclick={() => toggleHidden(item)}>
							{item.hidden ? 'Show again' : 'Hide'}
						</button>
					</div>
				</div>
			</li>
		{/each}
	</ul>

	{#if next}
		<button class="more" disabled={busy} onclick={() => load(true)}>{busy ? 'Loading…' : 'Load more'}</button>
	{:else if busy}
		<p class="muted">Loading…</p>
	{/if}
</main>

<style>
	.head {
		display: flex;
		align-items: baseline;
		justify-content: space-between;
		gap: 12px;
	}
	.sources {
		color: var(--accent);
	}
	.filters {
		display: flex;
		flex-direction: column;
		gap: 8px;
		margin-bottom: 16px;
	}
	.chips {
		display: flex;
		gap: 8px;
		flex-wrap: wrap;
	}
	.chips button.on {
		background: var(--accent);
		color: var(--accent-text);
		border-color: var(--accent);
	}
	.row {
		display: grid;
		grid-template-columns: minmax(0, 1fr) minmax(0, 1.4fr);
		gap: 8px;
	}
	.check {
		display: flex;
		align-items: center;
		gap: 8px;
		margin: 0;
		min-height: var(--touch);
	}
	.check input {
		width: auto;
		min-height: 0;
	}
	.tiles {
		list-style: none;
		margin: 0;
		padding: 0;
		display: flex;
		flex-direction: column;
		gap: 10px;
	}
	.tile {
		display: flex;
		gap: 12px;
		padding: 12px;
		background: var(--surface);
		border: 1px solid var(--border);
		border-radius: var(--radius);
	}
	.badge {
		flex: 0 0 44px;
		height: 44px;
		border-radius: var(--radius);
		background: var(--surface-2);
		color: var(--text-2);
		display: grid;
		place-items: center;
		font-weight: 600;
		font-size: 1.2rem;
	}
	.body {
		min-width: 0;
		flex: 1;
		display: flex;
		flex-direction: column;
		gap: 4px;
	}
	.meta {
		display: flex;
		flex-wrap: wrap;
		gap: 6px;
		font-size: 0.85rem;
	}
	.tag {
		background: var(--surface-2);
		border-radius: 999px;
		padding: 0 8px;
	}
	.title {
		font-weight: 600;
		color: var(--text);
		overflow-wrap: anywhere;
	}
	a.title {
		text-decoration: none;
	}
	a.title:hover {
		text-decoration: underline;
	}
	.summary {
		margin: 0;
		color: var(--text-2);
		font-size: 0.95rem;
		overflow-wrap: anywhere;
	}
	.actions {
		display: flex;
		justify-content: space-between;
		align-items: center;
		gap: 8px;
	}
	.small {
		font-size: 0.8rem;
	}
	.small-btn {
		min-height: 36px;
		padding: 0 12px;
		font-size: 0.9rem;
	}
	.more {
		width: 100%;
		margin-top: 12px;
	}
	@media (max-width: 420px) {
		.row {
			grid-template-columns: 1fr;
		}
	}
</style>
