<!--
	One row of the explorer: edit, hide, provenance and change history (proposal-data-first.md 9.4).
	Each value is Svelte text. A URL stays plain text: no link element and no image element (E-9).
	The save sends the shown values as "expected". The server refuses the save when the row changed.
	The server shows each portal image URL in a safe text form (hxxps://host[.]com/...). A save of a changed
	field that still holds this form writes the safe form, not the original URL. The panel warns first.
-->
<script lang="ts">
	import { untrack } from 'svelte';
	import { api, errorText } from '../../../lib/api';
	import { cellText } from '../../../lib/format';
	import AiMark from './AiMark.svelte';
	import {
		actionText,
		auditRowId,
		isAiChanged,
		isAiRow,
		rowKey,
		valueText,
		when,
		META_FIELDS,
		type AuditRow,
		type Column,
		type EditInfo,
		type Row,
		type TableInfo
	} from './data';

	let {
		table,
		row,
		info,
		onclose,
		onchanged
	}: {
		table: TableInfo;
		row: Row;
		info: EditInfo | null;
		onclose: () => void;
		onchanged: (row: Row | null) => void;
	} = $props();

	let current = $state<Row>({});
	let draft = $state<Record<string, string>>({});
	let busy = $state(false);
	let error = $state('');
	let message = $state('');
	let lastChangeSet = $state<number | null>(null);
	let history = $state<AuditRow[]>([]);
	// True after the person saw the safe-form warning. The next save goes on.
	let safeFormAck = $state(false);

	let key = $derived(rowKey(table, current));
	let rowId = $derived(auditRowId(table, current));
	let canEdit = $derived(Boolean(info?.editable && key));
	let hideCol = $derived(info?.hide_column ?? null);
	let hidden = $derived(hideCol ? current[hideCol] !== null && current[hideCol] !== undefined : false);
	let locked = $derived(Array.isArray(current.locked_fields) ? (current.locked_fields as string[]) : []);
	let dirty = $derived(table.columns.filter((c) => editable(c) && draft[c.name] !== toText(c, current[c.name])));
	// The server gives "hxxp" and "[.]" only in the safe form of a portal image URL (output_filter.defang).
	const SAFE_FORM = /hxxps?:|\[\.\]/i;
	let safeForm = $derived(dirty.filter((c) => SAFE_FORM.test(draft[c.name] ?? '')).map((c) => c.name));

	$effect(() => {
		const r = row;
		// Track only the row prop. reset() reads and writes other state.
		untrack(() => reset(r));
	});

	function reset(r: Row) {
		current = { ...r };
		const d: Record<string, string> = {};
		for (const c of table.columns) d[c.name] = toText(c, r[c.name]);
		draft = d;
		error = '';
		safeFormAck = false;
		loadHistory();
	}

	function editable(c: Column): boolean {
		return canEdit && Boolean(info?.columns[c.name]?.editable);
	}

	function toText(c: Column, v: unknown): string {
		if (v === null || v === undefined) return '';
		if (c.kind === 'json' || c.kind === 'array') return JSON.stringify(v, null, 1);
		return String(v);
	}

	function parse(c: Column, text: string): unknown {
		const t = text.trim();
		if (t === '') return null;
		if (c.kind === 'number') {
			const n = Number(t);
			if (!Number.isFinite(n)) throw new Error(`${c.name}: enter a number.`);
			return n;
		}
		if (c.kind === 'boolean') {
			if (t !== 'true' && t !== 'false') throw new Error(`${c.name}: select yes or no.`);
			return t === 'true';
		}
		if (c.kind === 'json' || c.kind === 'array') {
			try {
				return JSON.parse(t);
			} catch {
				throw new Error(`${c.name}: enter valid JSON.`);
			}
		}
		return text;
	}

	async function loadHistory() {
		if (!rowId) return;
		try {
			const r = await api<{ changes: AuditRow[] }>(
				`/api/changes/row?table=${encodeURIComponent(`${table.schema}.${table.name}`)}&row_id=${encodeURIComponent(rowId)}`
			);
			history = r.changes;
		} catch {
			history = [];
		}
	}

	async function reload() {
		if (!key) return;
		const params = Object.entries(key)
			.map(([k, v]) => `f=${encodeURIComponent(`${k}:eq:${v}`)}`)
			.join('&');
		const r = await api<{ rows: Row[] }>(`/api/explorer/tables/${table.schema}/${table.name}/rows?${params}&limit=1`);
		const fresh = r.rows[0] ?? null;
		if (fresh) reset(fresh);
		onchanged(fresh);
	}

	async function save(e: SubmitEvent) {
		e.preventDefault();
		if (!key || dirty.length === 0) return;
		error = '';
		message = '';
		if (safeForm.length && !safeFormAck) {
			// Stop the first save. The warning below the fields tells the person what the save writes.
			safeFormAck = true;
			return;
		}
		const values: Record<string, unknown> = {};
		const expected: Record<string, unknown> = {};
		try {
			for (const c of dirty) {
				values[c.name] = parse(c, draft[c.name]);
				expected[c.name] = current[c.name] ?? null;
			}
		} catch (err) {
			error = errorText(err);
			return;
		}
		busy = true;
		try {
			const r = await api<{ change_set_id: number | null; changed: string[] }>(
				`/api/explorer/tables/${table.schema}/${table.name}/edit`,
				{ method: 'POST', body: { key, values, expected } }
			);
			lastChangeSet = r.change_set_id;
			message = r.changed.length ? `Saved: ${r.changed.join(', ')}. The next pull keeps these values.` : 'Nothing changed.';
			await reload();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function setHidden(hide: boolean) {
		if (!key) return;
		busy = true;
		error = '';
		message = '';
		try {
			const r = await api<{ change_set_id: number | null }>(
				`/api/explorer/tables/${table.schema}/${table.name}/${hide ? 'hide' : 'unhide'}`,
				{ method: 'POST', body: { key } }
			);
			lastChangeSet = r.change_set_id;
			message = hide ? 'The row is hidden. It stays hidden after the next pull.' : 'The row shows again.';
			await reload();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function undoLast() {
		if (lastChangeSet === null) return;
		busy = true;
		error = '';
		try {
			await api(`/api/changes/${lastChangeSet}/undo`, { method: 'POST' });
			message = 'The change is undone.';
			lastChangeSet = null;
			await reload();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}
</script>

<section class="card panel" aria-label="Row">
	<div class="head">
		<button onclick={onclose}>Back to the table</button>
		<h2>
			{table.name}
			{#if key}<span class="muted mono">{Object.values(key).join(' / ')}</span>{/if}
		</h2>
		{#if isAiRow(current)}<AiMark unreviewed={current.review_state === 'unreviewed'} />{/if}
		{#if isAiChanged(current)}<AiMark kind="changed" />{/if}
		{#if hidden}<span class="tag">Hidden</span>{/if}
	</div>

	{#if info && !info.editable}<p class="muted">{info.reason}</p>{/if}
	{#if info?.editable && !key}<p class="muted">The row has no key value. It cannot be edited.</p>{/if}

	<form onsubmit={save}>
		<dl class="fields">
			{#each table.columns as col (col.name)}
				{@const ed = info?.columns[col.name]}
				<div class="field" class:locked={locked.includes(col.name)}>
					<dt>
						<label for={`f-${col.name}`} title={col.comment ?? col.type}>{col.name}</label>
						{#if locked.includes(col.name)}<span class="tag" title="A connector does not replace this value.">Locked</span>{/if}
					</dt>
					<dd>
						{#if editable(col)}
							{#if ed?.choices}
								<select id={`f-${col.name}`} bind:value={draft[col.name]}>
									{#if !col.not_null}<option value="">(empty)</option>{/if}
									{#each ed.choices as ch (ch)}<option value={ch}>{ch}</option>{/each}
								</select>
							{:else if col.kind === 'boolean'}
								<select id={`f-${col.name}`} bind:value={draft[col.name]}>
									{#if !col.not_null}<option value="">(empty)</option>{/if}
									<option value="true">yes</option>
									<option value="false">no</option>
								</select>
							{:else if col.kind === 'json' || col.kind === 'array'}
								<textarea id={`f-${col.name}`} rows="3" class="mono" bind:value={draft[col.name]}></textarea>
							{:else if col.type === 'date'}
								<input id={`f-${col.name}`} type="date" bind:value={draft[col.name]} />
							{:else}
								<input
									id={`f-${col.name}`}
									inputmode={col.kind === 'number' ? 'decimal' : undefined}
									autocomplete="off"
									bind:value={draft[col.name]}
								/>
							{/if}
						{:else}
							<span class="value" id={`f-${col.name}`}>{cellText(current[col.name]) || '(empty)'}</span>
						{/if}
					</dd>
				</div>
			{/each}
		</dl>
		{#if canEdit}
			<p class="muted small">Leave a field empty to clear it. Each save is one change with an undo.</p>
			{#if safeForm.length}
				<p class="warn" role="alert">
					These changed fields hold the safe text form of a portal image URL ("hxxp" or "[.]"):
					{safeForm.join(', ')}. A save writes this safe form, not the original URL. Remove the URL from the
					field, or select Discard.{safeFormAck ? ' Select "Save anyway" to save the safe form.' : ''}
				</p>
			{/if}
			<div class="actions">
				<button class="primary" disabled={busy || dirty.length === 0}>
					{safeForm.length && safeFormAck ? 'Save anyway' : 'Save'}{dirty.length ? ` (${dirty.length})` : ''}
				</button>
				{#if dirty.length}<button type="button" disabled={busy} onclick={() => reset(current)}>Discard</button>{/if}
				{#if info?.can_hide}
					<button type="button" disabled={busy} onclick={() => setHidden(!hidden)}>{hidden ? 'Show again' : 'Hide'}</button>
				{/if}
			</div>
		{/if}
	</form>

	{#if message}
		<p class="note" role="status">
			{message}
			{#if lastChangeSet !== null}<button class="link" disabled={busy} onclick={undoLast}>Undo</button>{/if}
		</p>
	{/if}
	{#if error}<p class="error" role="alert">{error}</p>{/if}

	<h3>Provenance</h3>
	<dl class="prov">
		{#if 'created_by' in current}<dt>Created by</dt><dd class="mono">{cellText(current.created_by)}</dd>{/if}
		{#if 'updated_by' in current}<dt>Last change by</dt><dd class="mono">{cellText(current.updated_by)}</dd>{/if}
		{#if 'source_id' in current}<dt>Source</dt><dd class="mono">{cellText(current.source_id)}</dd>{/if}
		{#if 'field_source' in current}<dt>Source of each column</dt><dd class="mono">{cellText(current.field_source)}</dd>{/if}
		{#if 'locked_fields' in current}<dt>Locked columns</dt><dd class="mono">{locked.length ? locked.join(', ') : 'none'}</dd>{/if}
	</dl>

	<h3>Change history</h3>
	{#if history.length === 0}
		<p class="muted">No change in the audit log.</p>
	{:else}
		<ul class="history">
			{#each history.filter((h) => !META_FIELDS.has(h.field ?? '')) as h (h.id)}
				<li>
					<span class="muted">{when(h.at)}</span>
					<strong>{h.actor_label ?? h.actor}</strong>
					{#if h.ai}<AiMark kind="changed" />{/if}
					<span>{actionText(h)}</span>
					{#if h.field}<span class="mono">{valueText(h.old_value, 60)} → {valueText(h.new_value, 60)}</span>{/if}
				</li>
			{/each}
		</ul>
	{/if}
</section>

<style>
	.panel {
		margin-top: 12px;
	}
	.head {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 8px;
		margin-bottom: 12px;
	}
	.head h2 {
		margin: 0;
		font-size: 1.1rem;
		display: flex;
		gap: 8px;
		align-items: baseline;
		flex-wrap: wrap;
	}
	.fields {
		margin: 0;
		display: grid;
		gap: 4px 12px;
	}
	.field {
		display: grid;
		grid-template-columns: minmax(110px, 30%) 1fr;
		gap: 8px;
		align-items: start;
		padding: 4px 0;
		border-bottom: 1px solid var(--border);
		min-width: 0;
	}
	@media (max-width: 520px) {
		.field {
			grid-template-columns: 1fr;
			gap: 2px;
		}
	}
	.field dt {
		display: flex;
		gap: 6px;
		align-items: center;
		flex-wrap: wrap;
		min-width: 0;
	}
	.field dt label {
		margin: 0;
		overflow-wrap: anywhere;
	}
	.field dd {
		margin: 0;
		min-width: 0;
	}
	.value {
		display: block;
		overflow-wrap: anywhere;
		white-space: pre-wrap;
		padding: 8px 0;
	}
	textarea {
		width: 100%;
		border-radius: var(--radius);
		border: 1px solid var(--border);
		background: var(--surface);
		padding: 8px;
	}
	.tag {
		display: inline-block;
		font-size: 0.75rem;
		padding: 1px 8px;
		border-radius: 999px;
		border: 1px solid var(--border);
		background: var(--surface-2);
		color: var(--text-2);
	}
	.actions {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
		margin: 8px 0;
		/* Keep Save in view while the person scrolls a long row. */
		position: sticky;
		bottom: 0;
		padding: 8px 0;
		background: var(--surface);
		border-top: 1px solid var(--border);
	}
	.small {
		font-size: 0.85rem;
	}
	.warn {
		margin: 8px 0;
		padding: 8px;
		border-radius: var(--radius);
		background: var(--warn-bg);
		color: var(--warn-text);
		overflow-wrap: anywhere;
	}
	.link {
		min-height: 0;
		padding: 0 4px;
		border: none;
		background: none;
		color: var(--accent);
		text-decoration: underline;
		font-weight: 600;
	}
	h3 {
		margin-top: 20px;
		font-size: 1rem;
	}
	.prov {
		display: grid;
		grid-template-columns: max-content 1fr;
		gap: 4px 12px;
		margin: 0;
		font-size: 0.9rem;
	}
	.prov dd {
		margin: 0;
		min-width: 0;
	}
	.history {
		list-style: none;
		padding: 0;
		margin: 0;
		display: flex;
		flex-direction: column;
		gap: 6px;
		font-size: 0.9rem;
	}
	.history li {
		display: flex;
		flex-wrap: wrap;
		gap: 6px;
		align-items: baseline;
		overflow-wrap: anywhere;
	}
</style>
