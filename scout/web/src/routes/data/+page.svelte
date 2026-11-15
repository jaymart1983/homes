<!--
	Read-only data explorer (proposal-data-first.md 9.4, PLAN.md E-9, subsystem-listings.md P8).
	Each cell is the Cell component: Svelte text only. A URL in a cell is plain text: no link and no image.
	The grid has no edit control in phase 0. AUD-01 adds edits.
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { api, errorText } from '../../lib/api';
	import Cell from '../../lib/explorer/Cell.svelte';

	interface TableRef {
		schema: string;
		name: string;
		kind: string;
		label: string | null;
		comment: string | null;
		estimated_rows: number;
	}
	interface Column {
		name: string;
		type: string;
		comment: string | null;
		sortable: boolean;
	}
	interface TableInfo extends TableRef {
		columns: Column[];
	}
	type Row = Record<string, unknown>;

	let tables = $state<TableRef[]>([]);
	let current = $state<TableInfo | null>(null);
	let rows = $state<Row[]>([]);
	let next = $state<string | null>(null);
	let q = $state('');
	let sort = $state<string | null>(null);
	let desc = $state(false);
	let busy = $state(false);
	let error = $state('');
	let selected = $state('');

	let schemas = $derived([...new Set(tables.map((t) => t.schema))]);

	onMount(async () => {
		try {
			const r = await api<{ tables: TableRef[] }>('/api/explorer/catalog');
			tables = r.tables;
		} catch (err) {
			error = errorText(err);
		}
	});

	async function open(key: string) {
		selected = key;
		if (!key) return;
		const [schema, name] = key.split('.');
		error = '';
		rows = [];
		next = null;
		sort = null;
		desc = false;
		q = '';
		try {
			current = await api<TableInfo>(`/api/explorer/tables/${schema}/${name}`);
			await load(false);
		} catch (err) {
			error = errorText(err);
		}
	}

	async function load(more: boolean) {
		if (!current) return;
		busy = true;
		error = '';
		const parts: [string, string][] = [['limit', '100']];
		if (sort) parts.push(['sort', sort]);
		if (desc) parts.push(['desc', 'true']);
		if (q.trim()) parts.push(['q', q.trim()]);
		if (more && next) parts.push(['cursor', next]);
		const params = parts.map(([k, v]) => `${k}=${encodeURIComponent(v)}`).join('&');
		try {
			const r = await api<{ rows: Row[]; next_cursor: string | null }>(
				`/api/explorer/tables/${current.schema}/${current.name}/rows?${params}`
			);
			rows = more ? [...rows, ...r.rows] : r.rows;
			next = r.next_cursor;
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	function sortBy(col: Column) {
		if (!col.sortable) return;
		if (sort === col.name) desc = !desc;
		else {
			sort = col.name;
			desc = false;
		}
		load(false);
	}

	function search(e: SubmitEvent) {
		e.preventDefault();
		load(false);
	}
</script>

<svelte:head><title>Data · Scout Guide</title></svelte:head>

<main class="page wide">
	<h1>Data</h1>
	<p class="muted">Read-only view of the tables in core, raw, jobs, ops and ref.</p>
	<p class="muted">
		Each value is plain text. Portal page URLs show as text. Portal image URLs show in a safe text form
		(hxxps and [.]). The app never loads them.
	</p>

	<label for="table">Table</label>
	<select id="table" value={selected} onchange={(e) => open(e.currentTarget.value)}>
		<option value="">Select a table</option>
		{#each schemas as s (s)}
			<optgroup label={s}>
				{#each tables.filter((t) => t.schema === s) as t (t.schema + '.' + t.name)}
					<option value={`${t.schema}.${t.name}`}>{t.name} (about {t.estimated_rows} rows)</option>
				{/each}
			</optgroup>
		{/each}
	</select>

	{#if current}
		{#if current.comment}<p class="muted">{current.comment}</p>{/if}
		<form class="search" onsubmit={search}>
			<input placeholder="Search text in this table" bind:value={q} aria-label="Search text" />
			<button disabled={busy}>Search</button>
		</form>
		<div class="grid-wrap">
			<table class="grid" data-testid="explorer-grid">
				<thead>
					<tr>
						{#each current.columns as col (col.name)}
							<th title={col.comment ?? col.type}>
								<button class="th" disabled={!col.sortable} onclick={() => sortBy(col)}>
									{col.name}{sort === col.name ? (desc ? ' ↓' : ' ↑') : ''}
								</button>
							</th>
						{/each}
					</tr>
				</thead>
				<tbody>
					{#each rows as row, i (i)}
						<tr>
							{#each current.columns as col (col.name)}
								<Cell value={row[col.name]} />
							{/each}
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
		<p class="muted">{rows.length} rows shown.</p>
		{#if next}<button onclick={() => load(true)} disabled={busy}>Load more</button>{/if}
	{/if}
	{#if error}<p class="error" role="alert">{error}</p>{/if}
</main>

<style>
	.wide {
		max-width: none;
	}
	.search {
		display: flex;
		gap: 8px;
		margin: 12px 0;
	}
	.search button {
		flex: none;
	}
	.grid-wrap {
		overflow: auto;
		max-width: 100%;
		max-height: 65vh;
		border: 1px solid var(--border);
		border-radius: var(--radius);
		background: var(--surface);
	}
	.grid {
		border-collapse: collapse;
		font-size: 0.85rem;
	}
	.grid th {
		border-bottom: 1px solid var(--border);
		padding: 4px 8px;
		text-align: left;
		white-space: nowrap;
		max-width: 320px;
		overflow: hidden;
		text-overflow: ellipsis;
		vertical-align: top;
	}
	.grid th {
		position: sticky;
		top: 0;
		background: var(--surface-2);
		padding: 0;
	}
	.th {
		border: none;
		background: none;
		min-height: 36px;
		font-weight: 600;
		width: 100%;
		text-align: left;
		padding: 0 8px;
	}
</style>
