<!--
	"Where did this come from?" drawer of the listing panel (proposal-data-first.md section 9.2).
	It loads the provenance only when the person opens it. It shows ids and times as text. It shows no URL.
-->
<script lang="ts">
	import { api, errorText } from '../api';
	import { date } from '../format';

	interface Provenance {
		listing: {
			source: string;
			source_name: string;
			source_kind: string;
			trust_rank: number;
			first_seen_at: string;
			last_seen_at: string;
			updated_at: string;
			created_by: string;
			updated_by: string;
			field_source: Record<string, string>;
			locked_fields: string[];
			last_run_id: number | null;
			detail_state: string;
			miss_count: number;
		};
		external_ids: { scheme: string; external_id: string }[];
		raw_records: { id: number; source: string; external_id: string; first_seen_at: string; last_seen_at: string; is_current: boolean; parse_status: string }[];
		last_run: { id: number; kind: string; started_at: string; finished_at: string | null; outcome: string | null } | null;
		detail: { fetched_at: string; mls_source_name: string | null } | null;
	}

	interface Props {
		listingId: number;
	}
	let { listingId }: Props = $props();

	/** Owner, 2026-11-18: old-app records add nothing once a current source sees the listing. Show them only alone. */
	function shownRecords(rows: Provenance['raw_records']): Provenance['raw_records'] {
		const current = rows.filter((r) => !r.source.startsWith('legacy-'));
		return current.length ? current : rows;
	}

	let data = $state<Provenance | null>(null);
	let error = $state('');
	let loading = false;

	async function load(e: Event) {
		if (!(e.currentTarget as HTMLDetailsElement).open || data || loading) return;
		loading = true;
		try {
			data = await api<Provenance>(`/api/listings/${listingId}/provenance`);
		} catch (err) {
			error = errorText(err);
		} finally {
			loading = false;
		}
	}

	function when(v: string | null | undefined): string {
		if (!v) return 'unknown';
		const d = new Date(v);
		return Number.isNaN(d.getTime()) ? v : d.toLocaleString('en-US', { dateStyle: 'medium', timeStyle: 'short' });
	}
</script>

<details class="prov" ontoggle={load} data-testid="provenance">
	<summary>Where did this come from?</summary>
	{#if error}
		<p class="error" role="alert">{error}</p>
	{:else if !data}
		<p class="muted">Loading…</p>
	{:else}
		{@const l = data.listing}
		<dl>
			<dt>Source</dt>
			<dd>{l.source_name} ({l.source}, rank {l.trust_rank})</dd>
			<dt>First seen</dt>
			<dd>{when(l.first_seen_at)}</dd>
			<dt>Last seen</dt>
			<dd>{when(l.last_seen_at)}</dd>
			<dt>Last change</dt>
			<dd>{when(l.updated_at)} by {l.updated_by}</dd>
			<dt>Created by</dt>
			<dd>{l.created_by}</dd>
			{#if data.last_run}
				<dt>Last run</dt>
				<dd>#{data.last_run.id} {data.last_run.kind}, {date(data.last_run.started_at)}, {data.last_run.outcome ?? 'running'}</dd>
			{/if}
			<dt>Detail data</dt>
			<dd>{data.detail ? `${when(data.detail.fetched_at)}${data.detail.mls_source_name ? `, ${data.detail.mls_source_name}` : ''}` : l.detail_state}</dd>
			{#if l.locked_fields.length}
				<dt>Locked fields</dt>
				<dd>{l.locked_fields.join(', ')}</dd>
			{/if}
		</dl>
		{#if Object.keys(l.field_source).length}
			<p class="sub">Source of each field</p>
			<ul class="mono small">
				{#each Object.entries(l.field_source) as [col, src] (col)}<li>{col}: {src}</li>{/each}
			</ul>
		{/if}
		{#if data.external_ids.length}
			<p class="sub">Ids at the sources</p>
			<ul class="mono small">
				{#each data.external_ids as x (x.scheme + x.external_id)}<li>{x.scheme}: {x.external_id}</li>{/each}
			</ul>
		{/if}
		{#if data.raw_records.length}
			<p class="sub">Raw records</p>
			<ul class="mono small">
				{#each shownRecords(data.raw_records) as r (r.id)}
					<li>#{r.id} {r.source} {r.external_id}, {when(r.last_seen_at)}{r.is_current ? '' : ' (old)'}{r.parse_status !== 'ok' ? `, ${r.parse_status}` : ''}</li>
				{/each}
			</ul>
		{/if}
	{/if}
</details>

<style>
	.prov {
		margin: 12px 0;
		border-top: 1px solid var(--border);
		padding-top: 8px;
	}
	summary {
		cursor: pointer;
		min-height: var(--touch);
		display: flex;
		align-items: center;
		font-weight: 600;
	}
	dl {
		display: grid;
		grid-template-columns: max-content 1fr;
		gap: 4px 12px;
		margin: 8px 0;
		font-size: 0.9rem;
	}
	dt {
		color: var(--text-2);
	}
	dd {
		margin: 0;
		overflow-wrap: anywhere;
	}
	.sub {
		margin: 8px 0 2px;
		font-size: 0.85rem;
		color: var(--text-2);
	}
	.small {
		font-size: 0.8rem;
		padding-left: 18px;
		margin: 0;
	}
</style>
