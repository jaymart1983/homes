<!--
	News sources (work package NEWS-01). The publisher feed list is a table that the admin edits.
	A member sees the list and the last read result. Only the admin can add, change or remove a feed.
	A feed URL shows as plain text. The page never opens a feed URL. Only the worker reads the feeds.
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { resolve } from '$app/paths';
	import { api, errorText } from '../../../../lib/api';
	import { session } from '../../../../lib/session.svelte';
	import { REGION_LABELS, age, categoryLabel, type Feed, type FeedList, type Region } from '../news';

	const CATEGORIES = ['local', 'real_estate', 'development', 'government', 'transportation', 'business', 'community'];

	interface Draft {
		name: string;
		feed_url: string;
		region: Region;
		category: string;
		area_filter: boolean;
		terms: string;
		enabled: boolean;
		note: string;
	}

	let list = $state<FeedList | null>(null);
	let error = $state('');
	let saved = $state('');
	let busy = $state(false);
	let editing = $state<number | 'new' | null>(null);
	let draft = $state<Draft>(blank());

	let isAdmin = $derived(session.user?.role === 'admin');
	let enabledCount = $derived(list?.feeds.filter((f) => f.enabled).length ?? 0);

	function blank(): Draft {
		return {
			name: '',
			feed_url: 'https://',
			region: 'utah',
			category: 'local',
			area_filter: true,
			terms: '',
			enabled: false,
			note: ''
		};
	}

	function fromFeed(f: Feed): Draft {
		return {
			name: f.name,
			feed_url: f.feed_url,
			region: f.region,
			category: f.category,
			area_filter: f.area_filter,
			terms: f.match_terms.join(', '),
			enabled: f.enabled,
			note: f.note ?? ''
		};
	}

	function body(d: Draft) {
		return {
			name: d.name.trim(),
			feed_url: d.feed_url.trim(),
			region: d.region,
			category: d.category,
			area_filter: d.area_filter,
			match_terms: d.terms
				.split(',')
				.map((t) => t.trim())
				.filter(Boolean),
			enabled: d.enabled,
			note: d.note.trim() || null
		};
	}

	async function load() {
		try {
			list = await api<FeedList>('/api/news/feeds');
		} catch (err) {
			error = errorText(err);
		}
	}

	function edit(target: Feed | 'new') {
		saved = '';
		error = '';
		editing = target === 'new' ? 'new' : target.id;
		draft = target === 'new' ? blank() : fromFeed(target);
	}

	async function save() {
		busy = true;
		error = '';
		saved = '';
		try {
			if (editing === 'new') {
				await api('/api/news/feeds', { method: 'POST', body: body(draft) });
				saved = 'The feed was added.';
			} else if (editing !== null) {
				await api(`/api/news/feeds/${editing}`, { method: 'PATCH', body: body(draft) });
				saved = 'The feed was changed.';
			}
			editing = null;
			await load();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function toggle(f: Feed) {
		error = '';
		saved = '';
		try {
			await api(`/api/news/feeds/${f.id}`, { method: 'PATCH', body: { enabled: !f.enabled } });
			await load();
		} catch (err) {
			error = errorText(err);
		}
	}

	async function remove(f: Feed) {
		if (!confirm(`Remove the feed "${f.name}"? The stored news items stay.`)) return;
		error = '';
		try {
			await api(`/api/news/feeds/${f.id}`, { method: 'DELETE' });
			saved = 'The feed was removed.';
			await load();
		} catch (err) {
			error = errorText(err);
		}
	}

	function statusText(f: Feed): string {
		if (!f.last_status) return 'Not read yet';
		const parts = [f.last_status.replace(/_/g, ' ')];
		if (f.last_http_status) parts.push(`HTTP ${f.last_http_status}`);
		if (f.last_status === 'ok' && f.last_item_count !== null) parts.push(`${f.last_item_count} items`);
		if (f.last_fetched_at) parts.push(age(f.last_fetched_at));
		return parts.join(' · ');
	}

	onMount(load);
</script>

<svelte:head><title>News sources · Scout Guide</title></svelte:head>

<main class="page">
	<p><a href={resolve('/feed/news')}>← News</a></p>
	<h1>News sources</h1>

	{#if list}
		<div class="card">
			<h2>Providers</h2>
			<ul class="plain">
				{#each list.providers as p (p.key)}
					<li>
						<strong>{p.key === 'news-google' ? 'Google News search' : 'Publisher feeds'}</strong>
						<span class="muted">
							· {p.enabled ? 'on' : 'off'} · {p.daily_request_budget ?? '–'} requests each day or fewer
						</span>
						{#if p.paused_until}<span class="note">Paused: {p.pause_reason ?? ''}</span>{/if}
					</li>
				{/each}
			</ul>
			<p class="muted small">
				The admin turns a provider on in the Jobs page. Google News is off after install. Its automated read
				can conflict with the terms of that site. {enabledCount} of {list.max_enabled} feeds are on.
			</p>
		</div>

		{#if isAdmin && editing === null}
			<button class="primary" onclick={() => edit('new')}>Add a feed</button>
		{/if}

		{#if editing !== null}
			<form class="card" onsubmit={(e) => (e.preventDefault(), save())}>
				<h2>{editing === 'new' ? 'New feed' : 'Change the feed'}</h2>
				<label for="f-name">Publisher name</label>
				<input id="f-name" required maxlength="120" bind:value={draft.name} />
				<label for="f-url">Feed URL (https only)</label>
				<input id="f-url" required maxlength="500" inputmode="url" bind:value={draft.feed_url} />
				<label for="f-region">Region</label>
				<select id="f-region" bind:value={draft.region}>
					{#each Object.entries(REGION_LABELS) as [key, label] (key)}
						<option value={key}>{label}</option>
					{/each}
				</select>
				<label for="f-cat">Default category</label>
				<select id="f-cat" bind:value={draft.category}>
					{#each CATEGORIES as c (c)}<option value={c}>{categoryLabel(c)}</option>{/each}
				</select>
				<label class="check"><input type="checkbox" bind:checked={draft.area_filter} /> Keep only items that name a place of the region</label>
				<p class="muted small">A Boise-area feed always keeps Boise-area items only.</p>
				<label for="f-terms">Place terms, with commas (empty: the default terms)</label>
				<input id="f-terms" maxlength="600" bind:value={draft.terms} />
				<label class="check"><input type="checkbox" bind:checked={draft.enabled} /> Read this feed each day</label>
				<label for="f-note">Note</label>
				<input id="f-note" maxlength="500" bind:value={draft.note} />
				<div class="buttons">
					<button type="submit" class="primary" disabled={busy}>Save</button>
					<button type="button" onclick={() => (editing = null)}>Cancel</button>
				</div>
			</form>
		{/if}

		{#if error}<p class="error" role="alert">{error}</p>{/if}
		{#if saved}<p class="muted" role="status">{saved}</p>{/if}

		{#each ['utah', 'boise'] as Region[] as r (r)}
			<h2>{REGION_LABELS[r]}</h2>
			<ul class="feeds">
				{#each list.feeds.filter((f) => f.region === r) as f (f.id)}
					<li class="card feed">
						<div class="top">
							<strong>{f.name}</strong>
							<span class="tag" class:on={f.enabled}>{f.enabled ? 'On' : 'Off'}</span>
						</div>
						<span class="mono small">{f.feed_url}</span>
						<span class="muted small">
							{categoryLabel(f.category)} · {f.area_filter || f.region === 'boise' ? 'area filter on' : 'area filter off'}
							{#if f.match_terms.length}· terms: {f.match_terms.join(', ')}{/if}
						</span>
						<span class="small" class:error={f.last_status !== null && f.last_status !== 'ok'}>{statusText(f)}</span>
						{#if f.last_error}<span class="muted small">{f.last_error}</span>{/if}
						{#if f.note}<span class="muted small">{f.note}</span>{/if}
						{#if isAdmin}
							<div class="buttons">
								<button onclick={() => toggle(f)}>{f.enabled ? 'Turn off' : 'Turn on'}</button>
								<button onclick={() => edit(f)}>Change</button>
								<button onclick={() => remove(f)}>Remove</button>
							</div>
						{/if}
					</li>
				{:else}
					<li class="muted">No feed.</li>
				{/each}
			</ul>
		{/each}
	{:else if error}
		<p class="error" role="alert">{error}</p>
	{:else}
		<p class="muted">Loading…</p>
	{/if}
</main>

<style>
	.plain,
	.feeds {
		list-style: none;
		margin: 0;
		padding: 0;
	}
	.plain li {
		margin-bottom: 6px;
	}
	.feed {
		display: flex;
		flex-direction: column;
		gap: 4px;
		margin-bottom: 10px;
	}
	.top {
		display: flex;
		justify-content: space-between;
		gap: 8px;
	}
	.tag {
		background: var(--surface-2);
		border-radius: 999px;
		padding: 0 10px;
		font-size: 0.85rem;
	}
	.tag.on {
		background: var(--accent);
		color: var(--accent-text);
	}
	.small {
		font-size: 0.85rem;
	}
	.check {
		display: flex;
		align-items: center;
		gap: 8px;
		color: var(--text);
	}
	.check input {
		width: auto;
		min-height: 0;
	}
	.buttons {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
		margin-top: 12px;
	}
</style>
