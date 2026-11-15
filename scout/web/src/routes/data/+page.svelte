<!--
	Data explorer (proposal-data-first.md 9.4, PLAN.md E-9, subsystem-listings.md P8, work package AUD-01).
	Each cell is the Cell component: Svelte text only. A URL in a cell is plain text: no link element and no image element.
	Edit is possible only on core tables. "Open" shows one row with edit, hide, provenance and history.
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { api, errorText } from '../../lib/api';
	import Cell from '../../lib/explorer/Cell.svelte';
	import AiMark from './AiMark.svelte';
	import RowPanel from './RowPanel.svelte';
	import { isAiChanged, isAiRow, rowKey, type Column, type EditInfo, type Row, type TableInfo, type TableRef } from './data';

	let tables = $state<TableRef[]>([]);
	let current = $state<TableInfo | null>(null);
	let info = $state<EditInfo | null>(null);
	let rows = $state<Row[]>([]);
	let next = $state<string | null>(null);
	let q = $state('');
	let sort = $state<string | null>(null);
	let desc = $state(false);
	let busy = $state(false);
	let error = $state('');
	let selected = $state('');
	let openIndex = $state<number | null>(null);

	let schemas = $derived([...new Set(tables.map((t) => t.schema))]);
	let hasProvenance = $derived(Boolean(current?.columns.some((c) => c.name === 'created_by' || c.name === 'review_state')));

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
		openIndex = null;
		info = null;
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
			info = await api<EditInfo>(`/api/explorer/tables/${schema}/${name}/edit-info`);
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
		openIndex = null;
		load(false);
	}

	function search(e: SubmitEvent) {
		e.preventDefault();
		openIndex = null;
		load(false);
	}

	function changed(i: number, row: Row | null) {
		if (row) rows[i] = row;
	}
</script>

<svelte:head><title>Data · Scout Guide</title></svelte:head>

<main class="page wide">
	<h1>Data</h1>
	<p class="muted">
		Tables in core, raw, jobs, ops and ref. You can edit core tables. Each edit has an undo in Recent changes.
	</p>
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

	{#if current && openIndex !== null && rows[openIndex]}
		<RowPanel
			table={current}
			row={rows[openIndex]}
			{info}
			onclose={() => (openIndex = null)}
			onchanged={(r) => changed(openIndex ?? 0, r)}
		/>
	{:else if current}
		{#if current.comment}<p class="muted">{current.comment}</p>{/if}
		<p class="muted small">{info?.editable ? 'Editable table. Tap Open on a row.' : 'Read-only table.'}</p>
		<form class="search" onsubmit={search}>
			<input placeholder="Search text in this table" bind:value={q} aria-label="Search text" />
			<button disabled={busy}>Search</button>
		</form>
		<div class="grid-wrap">
			<table class="grid" data-testid="explorer-grid">
				<thead>
					<tr>
						<th class="open-col"><span class="sr">Row</span></th>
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
							<td class="open-col">
								{#if rowKey(current, row)}
									<button class="open" onclick={() => (openIndex = i)}>Open</button>
								{/if}
								{#if hasProvenance && isAiRow(row)}<AiMark compact unreviewed={row.review_state === 'unreviewed'} />{/if}
								{#if hasProvenance && isAiChanged(row)}<AiMark compact kind="changed" />{/if}
							</td>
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
	.small {
		font-size: 0.85rem;
		margin: 8px 0 0;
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
		z-index: 1;
	}
	.grid .open-col {
		position: sticky;
		left: 0;
		background: var(--surface);
		z-index: 1;
		max-width: none;
	}
	.grid th.open-col {
		background: var(--surface-2);
		z-index: 2;
	}
	.open {
		min-height: 32px;
		padding: 0 10px;
		font-size: 0.85rem;
		margin-right: 4px;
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
	.sr {
		position: absolute;
		width: 1px;
		height: 1px;
		overflow: hidden;
		clip: rect(0 0 0 0);
	}
</style>
