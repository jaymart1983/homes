<!--
	Filter sheet of the listing layer (PLAN.md section 9.2, work package UI-01).
	Filters: price, beds, baths, size, status, list date, area, amenity clusters (AI-11b) and ratings. Builder plans,
	out-of-band rows and rows that a person rated down stay hidden until the person includes them.
	Each change applies to the map at once.
	The person can save the filters as a saved search with a notify choice (feed or push).
-->
<script lang="ts">
	import { onMount, type Snippet } from 'svelte';
	import { errorText } from '../api';
	import { dismiss } from '../components/dismiss';
	import { session } from '../session.svelte';
	import { actorOf, listingMarks, type Rater } from './marks.svelte';
	import type { Area } from '../search/search';
	import { CLUSTER_DISTANCES, DEFAULT_FILTERS, normalizeFilters, STATUSES, type ListingFilters, type RatingFilter, type Status } from './filters';
	import { createSaved, deleteSaved, listSaved, NOTIFY_CHOICES, updateSaved, type Notify, type SavedSearch } from './saved';

	interface Props {
		filters: ListingFilters;
		areas: Area[];
		shown: number;
		onchange: (f: ListingFilters) => void;
		onclose: () => void;
		/** S5: "Hide layer" turns the listing layer off. */
		onhide?: () => void;
		/** The Files part of the one Filter panel of the map (owner, 2026-11-18). */
		files?: Snippet;
	}
	let { filters, areas, shown, onchange, onclose, onhide, files }: Props = $props();

	let saved = $state<SavedSearch[]>([]);
	let name = $state('');
	let notify = $state<Notify>('feed');
	let message = $state('');
	let error = $state('');
	let busy = $state(false);

	const BEDS = [1, 2, 3, 4, 5];
	const BATHS = [1, 1.5, 2, 2.5, 3, 4];
	const DAYS = [1, 3, 7, 14, 30, 90];
	const REGION_LABEL: Record<string, string> = { utah: 'Utah', boise: 'Boise' };

	let areaGroups = $derived.by(() => {
		const groups: { region: string; items: Area[] }[] = [];
		for (const region of ['utah', 'boise']) {
			const items = areas
				.filter((a) => a.region === region && ['county', 'city', 'township', 'district', 'neighborhood'].includes(a.kind))
				.sort((a, b) => (a.kind === 'county' ? -1 : 0) - (b.kind === 'county' ? -1 : 0) || a.name.localeCompare(b.name));
			if (items.length) groups.push({ region, items });
		}
		return groups;
	});

	onMount(() => {
		const ctrl = new AbortController();
		listSaved(ctrl.signal)
			.then((r) => (saved = r))
			.catch((err) => {
				if (!ctrl.signal.aborted) error = errorText(err);
			});
		return () => ctrl.abort();
	});

	function set<K extends keyof ListingFilters>(key: K, value: ListingFilters[K]) {
		onchange(normalizeFilters({ ...filters, [key]: value }));
	}

	function numberFrom(e: Event): number | null {
		const v = (e.currentTarget as HTMLInputElement | HTMLSelectElement).value.trim();
		if (v === '') return null;
		const n = Number(v);
		return Number.isFinite(n) && n >= 0 ? n : null;
	}

	function toggleStatus(s: Status) {
		const next = filters.statuses.includes(s) ? filters.statuses.filter((x) => x !== s) : [...filters.statuses, s];
		if (next.length) set('statuses', next);
	}

	/** The name of the other person, from the marks. "Other" when the other person has no mark yet. */
	let otherName = $derived(
		listingMarks.rows.find((m) => actorOf(m) === 'user' && m.user_id !== null && m.user_id !== session.user?.id)?.user_name || 'Other'
	);
	let raterChoices = $derived<{ id: Rater; label: string }[]>([
		{ id: 'me', label: 'Me' },
		{ id: 'other', label: otherName },
		{ id: 'air', label: 'AiR' },
		{ id: 'aif', label: 'AiF' }
	]);

	function toggleRater(w: Rater) {
		const next = filters.rated_by.includes(w) ? filters.rated_by.filter((x) => x !== w) : [...filters.rated_by, w];
		set('rated_by', next);
	}
	const RATING_CHOICES: { id: RatingFilter; label: string; tip: string }[] = [
		{ id: 'any', label: 'Any', tip: 'Up or down' },
		{ id: 'up', label: '👍', tip: 'Thumb up' },
		{ id: 'down', label: '👎', tip: 'Thumb down' }
	];

	function toggleArea(id: number) {
		const next = filters.area_ids.includes(id) ? filters.area_ids.filter((x) => x !== id) : [...filters.area_ids, id];
		set('area_ids', next);
	}

	async function save(e: SubmitEvent) {
		e.preventDefault();
		busy = true;
		error = '';
		message = '';
		try {
			const existing = saved.find((s) => s.mine && s.name.toLowerCase() === name.trim().toLowerCase());
			const row = existing ? await updateSaved(existing.id, name, filters, notify) : await createSaved(name, filters, notify);
			saved = [row, ...saved.filter((s) => s.id !== row.id)];
			message = existing ? `Saved search "${row.name}" updated.` : `Saved search "${row.name}" created.`;
			name = '';
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function remove(s: SavedSearch) {
		busy = true;
		error = '';
		try {
			await deleteSaved(s.id);
			saved = saved.filter((x) => x.id !== s.id);
			message = `Saved search "${s.name}" deleted.`;
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}
</script>

<aside class="sheet" aria-label="Filters" data-testid="filter-sheet" use:dismiss={{ onclose, ignore: '[data-testid="pill-bar"], [data-testid="filter-button"]' }}>
	<div class="head">
		<h2>Filters</h2>
		<span class="muted">{shown} listings</span>
		<button onclick={() => onchange(normalizeFilters(DEFAULT_FILTERS))}>Reset</button>
		<button class="primary" onclick={onclose}>Done</button>
	</div>

	<h3 class="group">Listings</h3>
	<div class="grid2">
		<div>
			<label for="f-price-min">Price from (USD)</label>
			<input id="f-price-min" type="number" inputmode="numeric" min="0" step="10000" value={filters.price_min ?? ''} onchange={(e) => set('price_min', numberFrom(e))} />
		</div>
		<div>
			<label for="f-price-max">Price to (USD)</label>
			<input id="f-price-max" type="number" inputmode="numeric" min="0" step="10000" value={filters.price_max ?? ''} onchange={(e) => set('price_max', numberFrom(e))} />
		</div>
		<div>
			<label for="f-beds">Beds</label>
			<select id="f-beds" value={filters.beds_min ?? ''} onchange={(e) => set('beds_min', numberFrom(e))}>
				<option value="">Any</option>
				{#each BEDS as b (b)}<option value={b}>{b}+</option>{/each}
			</select>
		</div>
		<div>
			<label for="f-baths">Baths</label>
			<select id="f-baths" value={filters.baths_min ?? ''} onchange={(e) => set('baths_min', numberFrom(e))}>
				<option value="">Any</option>
				{#each BATHS as b (b)}<option value={b}>{b}+</option>{/each}
			</select>
		</div>
		<div>
			<label for="f-sqft-min">Size from (sq ft)</label>
			<input id="f-sqft-min" type="number" inputmode="numeric" min="0" step="100" value={filters.sqft_min ?? ''} onchange={(e) => set('sqft_min', numberFrom(e))} />
		</div>
		<div>
			<label for="f-sqft-max">Size to (sq ft)</label>
			<input id="f-sqft-max" type="number" inputmode="numeric" min="0" step="100" value={filters.sqft_max ?? ''} onchange={(e) => set('sqft_max', numberFrom(e))} />
		</div>
	</div>

	<label for="f-days">Listed</label>
	<select id="f-days" value={filters.listed_within_days ?? ''} onchange={(e) => set('listed_within_days', numberFrom(e))}>
		<option value="">Any time</option>
		{#each DAYS as d (d)}<option value={d}>In the last {d} {d === 1 ? 'day' : 'days'}</option>{/each}
	</select>

	<fieldset>
		<legend>Status</legend>
		<div class="checks">
			{#each STATUSES as s (s.id)}
				<label class="check"><input type="checkbox" checked={filters.statuses.includes(s.id)} onchange={() => toggleStatus(s.id)} />{s.label}</label>
			{/each}
		</div>
	</fieldset>

	<fieldset data-testid="rating-filter">
		<legend title="Show only the listings that one of these rated. None checked and Any: all listings. None checked with 👍 or 👎: rated by anyone.">
			Rated by {filters.rated_by.length ? '' : '(anyone)'}
		</legend>
		<div class="checks">
			{#each raterChoices as c (c.id)}
				<label class="check"><input type="checkbox" checked={filters.rated_by.includes(c.id)} onchange={() => toggleRater(c.id)} />{c.label}</label>
			{/each}
		</div>
		<div class="checks" role="radiogroup" aria-label="Rating">
			{#each RATING_CHOICES as c (c.id)}
				<label class="check" title={c.tip}><input type="radio" name="rating-dir" value={c.id} checked={filters.rating === c.id} onchange={() => set('rating', c.id)} aria-label={c.tip} />{c.label}</label>
			{/each}
		</div>
	</fieldset>

	<fieldset>
		<legend>Also show</legend>
		<label class="check"><input type="checkbox" checked={filters.include_builder_plans} onchange={(e) => set('include_builder_plans', e.currentTarget.checked)} />Builder plans</label>
		<label class="check"><input type="checkbox" checked={filters.include_out_of_band} onchange={(e) => set('include_out_of_band', e.currentTarget.checked)} />Outside the price band</label>
		<label class="check"><input type="checkbox" checked={filters.include_dismissed} onchange={(e) => set('include_dismissed', e.currentTarget.checked)} />Rated 👎 by a person</label>
	</fieldset>

	<fieldset>
		<legend>Area {filters.area_ids.length ? `(${filters.area_ids.length})` : '(all)'}</legend>
		{#each areaGroups as g (g.region)}
			<p class="region">{REGION_LABEL[g.region] ?? g.region}</p>
			<div class="checks">
				{#each g.items as a (a.id)}
					<label class="check"><input type="checkbox" checked={filters.area_ids.includes(a.id)} onchange={() => toggleArea(a.id)} />{a.name}</label>
				{/each}
			</div>
		{/each}
	</fieldset>

	<fieldset data-testid="cluster-filters">
		<legend>Clusters</legend>
		<div class="grid2">
			<div>
				<label for="f-near-live" title="A stored cluster of a Live near rule. Straight-line distance.">Near a Live-near cluster</label>
				<select id="f-near-live" value={filters.near_live_m ?? ''} onchange={(e) => set('near_live_m', numberFrom(e))}>
					<option value="">Any</option>
					{#each CLUSTER_DISTANCES as d (d)}<option value={d}>{d === 0 ? 'Inside' : `Within ${d} m`}</option>{/each}
				</select>
			</div>
			<div>
				<label for="f-not-avoid" title="A stored cluster of an Avoid rule. Straight-line distance.">Not near an Avoid cluster</label>
				<select id="f-not-avoid" value={filters.not_near_avoid_m ?? ''} onchange={(e) => set('not_near_avoid_m', numberFrom(e))}>
					<option value="">Off</option>
					{#each CLUSTER_DISTANCES as d (d)}<option value={d}>{d === 0 ? 'Not inside' : `Not within ${d} m`}</option>{/each}
				</select>
			</div>
		</div>
	</fieldset>

	<form class="save" onsubmit={save}>
		<h3>Save this search</h3>
		<label for="s-name">Name</label>
		<input id="s-name" maxlength="80" bind:value={name} required />
		<label for="s-notify">New matches</label>
		<select id="s-notify" bind:value={notify}>
			{#each NOTIFY_CHOICES as c (c.id)}<option value={c.id}>{c.label}</option>{/each}
		</select>
		<p><button class="primary" disabled={busy || !name.trim()}>Save search</button></p>
	</form>
	{#if message}<p class="muted" role="status">{message}</p>{/if}
	{#if error}<p class="error" role="alert">{error}</p>{/if}

	{#if saved.length}
		<h3>Saved searches</h3>
		<ul class="saved" data-testid="saved-searches">
			{#each saved as s (s.id)}
				<li>
					<div>
						<strong>{s.name}</strong>
						<span class="muted small">{s.mine ? 'Yours' : s.user_name} · {NOTIFY_CHOICES.find((c) => c.id === s.notify)?.label ?? s.notify}</span>
					</div>
					<div class="actions">
						<button onclick={() => onchange(normalizeFilters(s.filters))}>Use</button>
						{#if s.mine}<button onclick={() => remove(s)} disabled={busy} aria-label={`Delete ${s.name}`}>Delete</button>{/if}
					</div>
				</li>
			{/each}
		</ul>
	{/if}
	{#if files}
		<h3 class="group" data-testid="files-filter-head">Files</h3>
		{@render files()}
	{/if}
	{#if onhide}
		<div class="foot">
			<button class="hide" onclick={onhide} data-testid="hide-layer">Hide layer</button>
		</div>
	{/if}
</aside>

<style>
	.sheet {
		position: absolute;
		z-index: 20;
		background: var(--surface);
		box-shadow: var(--shadow);
		padding: 12px 16px 24px;
		overflow-y: auto;
		overscroll-behavior: contain;
		left: 8px;
		right: 8px;
		bottom: 8px;
		top: calc(8px + var(--safe-top));
		border-radius: var(--radius);
	}
	/* Desktop: under the Filter button at the right, left of the File tiles (--peek). */
	@media (min-width: 800px) {
		.sheet {
			left: auto;
			right: calc(var(--peek, 72px) + 12px);
			top: calc(64px + var(--safe-top));
			bottom: 16px;
			width: 380px;
			border-radius: 16px;
		}
	}
	.group {
		margin: 14px 0 6px;
		padding-top: 10px;
		border-top: 1px solid var(--border);
		font-size: 0.8rem;
		text-transform: uppercase;
		letter-spacing: 0.06em;
		color: var(--text-2);
	}
	.head {
		display: flex;
		align-items: center;
		gap: 8px;
		position: sticky;
		top: -12px;
		background: var(--surface);
		padding: 4px 0 8px;
		z-index: 1;
	}
	.foot {
		display: flex;
		justify-content: flex-end;
		border-top: 1px solid var(--border);
		margin-top: 16px;
		padding-top: 8px;
	}
	.hide {
		color: var(--danger);
	}
	.head h2 {
		margin: 0;
		font-size: 1.2rem;
	}
	.head .muted {
		flex: 1;
		font-size: 0.85rem;
	}
	.grid2 {
		display: grid;
		grid-template-columns: 1fr 1fr;
		gap: 0 10px;
	}
	fieldset {
		border: none;
		padding: 0;
		margin: 12px 0 0;
	}
	legend {
		font-size: 0.9rem;
		color: var(--text-2);
		margin-bottom: 4px;
	}
	.checks {
		display: flex;
		flex-wrap: wrap;
		gap: 0 12px;
	}
	label.check {
		display: flex;
		align-items: center;
		gap: 6px;
		min-height: var(--touch);
		margin: 0;
		color: var(--text);
		font-size: 0.95rem;
	}
	label.check input {
		width: 20px;
		min-height: 20px;
		height: 20px;
		margin: 0;
	}
	.region {
		margin: 6px 0 0;
		font-weight: 600;
		font-size: 0.9rem;
	}
	.save {
		border-top: 1px solid var(--border);
		margin-top: 16px;
		padding-top: 8px;
	}
	h3 {
		font-size: 1rem;
		margin: 12px 0 4px;
	}
	.saved {
		list-style: none;
		padding: 0;
		margin: 0;
	}
	.saved li {
		display: flex;
		justify-content: space-between;
		align-items: center;
		gap: 8px;
		padding: 6px 0;
		border-bottom: 1px solid var(--border);
	}
	.saved li > div:first-child {
		display: flex;
		flex-direction: column;
		min-width: 0;
	}
	.actions {
		display: flex;
		gap: 6px;
	}
	.small {
		font-size: 0.8rem;
	}
</style>
