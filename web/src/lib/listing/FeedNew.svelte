<!--
	Feed > New (PLAN.md section 9.2 and 12.4): new, active and removed counts for the selected area,
	new matches of the saved searches (notify feed or push), price changes and favorites.
	A tap on a listing opens it on the map.
-->
<script lang="ts">
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { onMount } from 'svelte';
	import { api, errorText } from '../api';
	import { count, date, price } from '../format';
	import type { Area } from '../search/search';
	import ScopeToggle from '../sharing/ScopeToggle.svelte';
	import ShareButton from '../sharing/ShareButton.svelte';
	import type { ShareScope } from '../sharing/api';
	import type { SavedSearch } from './saved';

	interface Counts {
		new: number;
		active: number;
		pending: number;
		unknown_status: number;
		removed: number;
	}
	interface Row {
		id: number;
		address_line: string;
		unit: string | null;
		city: string | null;
		status: string;
		list_price: number | null;
		beds: number | null;
		baths: number | null;
		sqft: number | null;
		list_date?: string | null;
		at?: string;
		old_price?: number | null;
		new_price?: number | null;
		favorite_of?: string[];
	}
	interface FeedNew {
		saved_searches: { saved_search: SavedSearch; error: string | null; matches: Row[] }[];
		price_changes: Row[];
		favorites: Row[];
	}

	const AREA_KEY = 'scout.feed-area';
	const DAY_CHOICES = [1, 7, 14, 30];

	let areas = $state<Area[]>([]);
	let areaId = $state<number | null>(readArea());
	let days = $state(7);
	let scope = $state<ShareScope>('all');
	let counts = $state<Counts | null>(null);
	let feed = $state<FeedNew | null>(null);
	let error = $state('');

	let areaChoices = $derived(
		areas
			.filter((a) => ['county', 'city', 'township', 'district'].includes(a.kind))
			.sort((a, b) => a.region.localeCompare(b.region) || (a.kind === 'county' ? -1 : 0) - (b.kind === 'county' ? -1 : 0) || a.name.localeCompare(b.name))
	);

	function readArea(): number | null {
		try {
			const v = Number(localStorage.getItem(AREA_KEY));
			return Number.isInteger(v) && v > 0 ? v : null;
		} catch {
			return null;
		}
	}

	function writeArea(v: number | null) {
		try {
			if (v === null) localStorage.removeItem(AREA_KEY);
			else localStorage.setItem(AREA_KEY, String(v));
		} catch {
			// The choice applies to this page view only.
		}
	}

	onMount(() => {
		const ctrl = new AbortController();
		api<{ areas: Area[] }>('/api/areas', { signal: ctrl.signal })
			.then((r) => {
				areas = r.areas;
				if (areaId !== null && !r.areas.some((a) => a.id === areaId)) areaId = null;
			})
			.catch((err) => {
				if (!ctrl.signal.aborted) error = errorText(err);
			});
		return () => ctrl.abort();
	});

	$effect(() => {
		const q = `days=${days}` + (areaId !== null ? `&area_id=${areaId}` : '');
		const ctrl = new AbortController();
		counts = null;
		api<{ counts: Counts }>(`/api/feed/summary?${q}`, { signal: ctrl.signal })
			.then((r) => (counts = r.counts))
			.catch((err) => {
				if (!ctrl.signal.aborted) error = errorText(err);
			});
		return () => ctrl.abort();
	});

	$effect(() => {
		const ctrl = new AbortController();
		const sq = scope !== 'all' ? `&scope=${scope}` : '';
		api<FeedNew>(`/api/feed/new?days=${days}${sq}`, { signal: ctrl.signal })
			.then((r) => (feed = r))
			.catch((err) => {
				if (!ctrl.signal.aborted) error = errorText(err);
			});
		return () => ctrl.abort();
	});

	function open(id: number) {
		// The path comes from resolve(). The query names the listing to open.
		// eslint-disable-next-line svelte/no-navigation-without-resolve
		goto(`${resolve('/')}?listing=${id}`);
	}

	function facts(r: Row): string {
		return [count(r.beds, 'bd'), count(r.baths, 'ba'), count(r.sqft, 'sq ft')].filter(Boolean).join(' · ');
	}
</script>

<div class="controls">
	<div>
		<label for="feed-area">Area</label>
		<select id="feed-area" value={areaId ?? ''} onchange={(e) => ((areaId = e.currentTarget.value ? Number(e.currentTarget.value) : null), writeArea(areaId))}>
			<option value="">All areas</option>
			{#each areaChoices as a (a.id)}<option value={a.id}>{a.name} ({a.region === 'utah' ? 'Utah' : 'Boise'})</option>{/each}
		</select>
	</div>
	<div>
		<label for="feed-days">Period</label>
		<select id="feed-days" bind:value={days}>
			{#each DAY_CHOICES as d (d)}<option value={d}>Last {d} {d === 1 ? 'day' : 'days'}</option>{/each}
		</select>
	</div>
</div>

<div class="scope-row">
	<ScopeToggle value={scope} onchange={(next) => (scope = next)} label="Filter saved searches and favorites" />
</div>

<div class="counts" data-testid="feed-counts" aria-live="polite">
	<div class="count"><span class="n" data-testid="count-new">{counts ? counts.new : '…'}</span><span>New</span></div>
	<div class="count"><span class="n" data-testid="count-active">{counts ? counts.active : '…'}</span><span>Active</span></div>
	<div class="count"><span class="n" data-testid="count-removed">{counts ? counts.removed : '…'}</span><span>Removed</span></div>
</div>
{#if counts}
	<p class="muted small">Also {counts.pending} pending and {counts.unknown_status} with an unknown status. Counts include listings in the price band only, with no builder plans.</p>
{/if}
{#if error}<p class="error" role="alert">{error}</p>{/if}

{#if feed}
	<h2>Saved searches</h2>
	{#each feed.saved_searches as g (g.saved_search.id)}
		<section class="card">
			<div class="card-head">
				<h3>{g.saved_search.name} <span class="muted small">({g.saved_search.mine ? 'yours' : g.saved_search.user_name}, {g.saved_search.notify})</span></h3>
				{#if g.saved_search.mine}
					<ShareButton itemType="saved_search" itemId={g.saved_search.id} title={`Share ${g.saved_search.name}`} compact />
				{/if}
			</div>
			{#if g.error}
				<p class="error">{g.error}</p>
			{:else if g.matches.length === 0}
				<p class="muted">No new matches in the period.</p>
			{:else}
				<ul class="rows">
					{#each g.matches as r (r.id)}
						<li><button onclick={() => open(r.id)}><strong>{price(r.list_price)}</strong> {r.address_line}{r.city ? `, ${r.city}` : ''} <span class="muted small">{facts(r)}{r.list_date ? ` · listed ${date(r.list_date)}` : ''}</span></button></li>
					{/each}
				</ul>
			{/if}
		</section>
	{:else}
		<p class="muted">No saved search with a feed or push notice. Save one in the filter sheet of the map.</p>
	{/each}

	<h2>Price changes</h2>
	{#if feed.price_changes.length}
		<ul class="rows card" data-testid="price-changes">
			{#each feed.price_changes as r (r.id + (r.at ?? ''))}
				<li><button onclick={() => open(r.id)}>{r.address_line}{r.city ? `, ${r.city}` : ''}: {r.old_price != null ? `${price(r.old_price)} → ` : ''}<strong>{price(r.new_price)}</strong> <span class="muted small">{date(r.at)}</span></button></li>
			{/each}
		</ul>
	{:else}
		<p class="muted">No price change in the period.</p>
	{/if}

	<h2>Favorites</h2>
	{#if feed.favorites.length}
		<ul class="rows card" data-testid="favorites">
			{#each feed.favorites as r (r.id)}
				<li><button onclick={() => open(r.id)}><strong>{price(r.list_price)}</strong> {r.address_line}{r.city ? `, ${r.city}` : ''} <span class="muted small">👍 {(r.favorite_of ?? []).join(', ')}</span></button></li>
			{/each}
		</ul>
	{:else}
		<p class="muted">No 👍 ratings yet. Rate a listing with the 👍 button.</p>
	{/if}
{/if}

<style>
	.controls {
		display: grid;
		grid-template-columns: 2fr 1fr;
		gap: 0 10px;
	}
	.scope-row {
		margin-top: 10px;
	}
	.card-head {
		display: flex;
		justify-content: space-between;
		align-items: center;
		gap: 8px;
	}
	.counts {
		display: grid;
		grid-template-columns: repeat(3, 1fr);
		gap: 8px;
		margin: 16px 0 8px;
	}
	.count {
		background: var(--surface-bg, var(--surface));
		border: var(--card-border, 1px solid var(--border-subtle));
		border-radius: var(--r-lg, var(--radius));
		box-shadow: var(--shadow-card, var(--shadow));
		backdrop-filter: blur(var(--surface-blur, 0px));
		-webkit-backdrop-filter: blur(var(--surface-blur, 0px));
		padding: 12px 8px;
		display: flex;
		flex-direction: column;
		align-items: center;
	}
	.n {
		font-size: 1.8rem;
		font-weight: 700;
	}
	h2 {
		font-size: 1.1rem;
		margin-top: 20px;
	}
	h3 {
		font-size: 1rem;
	}
	.rows {
		list-style: none;
		padding: 0;
		margin: 0;
	}
	.card.rows {
		padding: 4px 8px;
	}
	.rows button {
		display: block;
		width: 100%;
		text-align: left;
		border: none;
		background: none;
		padding: 8px 4px;
		border-bottom: 1px solid var(--border);
		border-radius: 0;
	}
	.small {
		font-size: 0.85rem;
	}
</style>
