<!--
	Cluster card (work package AI-11b, subsystem-area-intel.md section 7.6).
	It shows the count for each category, the home count, the homes for each acre, the cluster length and
	the place list with each status and its source. The full reason of a status is in the tooltip.
	Each text comes from the API as plain text.
-->
<script lang="ts">
	import { errorText } from '../api';
	import { STATUS_LABEL } from '../place/status';
	import { loadClusterPlaces, type ClusterPlace, type ClusterProps } from './api';
	import { reasonLabel } from './rules';

	interface Props {
		cluster: ClusterProps;
		ruleName: string;
		color: string;
		onclose: () => void;
	}
	let { cluster, ruleName, color, onclose }: Props = $props();

	let places = $state<ClusterPlace[] | null>(null);
	let error = $state('');

	const COUNT_LABELS: [string, string][] = [
		['restaurant', 'Restaurants'],
		['coffee', 'Coffee shops'],
		['wine', 'Wine bars'],
		['brewery', 'Breweries'],
		['bar', 'Bars'],
		['fast_food', 'Fast food'],
		['other', 'Other']
	];

	$effect(() => {
		const ids = cluster.place_ids;
		places = null;
		error = '';
		const ctrl = new AbortController();
		loadClusterPlaces(ids, ctrl.signal)
			.then((r) => (places = r))
			.catch((err) => {
				if (!ctrl.signal.aborted) error = errorText(err);
			});
		return () => ctrl.abort();
	});

	let counts = $derived(COUNT_LABELS.filter(([k]) => (cluster.counts[k] ?? 0) > 0).map(([k, label]) => ({ key: k, label, n: cluster.counts[k] })));
</script>

<aside class="panel" aria-label="Cluster details" data-testid="cluster-card">
	<button class="close" onclick={onclose} aria-label="Close">×</button>
	<p class="kind"><span class="dot" style:background={color}></span>{ruleName} · {cluster.area}</p>
	<h2>{cluster.n_places} places</h2>
	<dl class="facts" data-testid="cluster-facts">
		{#each counts as c (c.key)}<dt>{c.label}</dt><dd>{c.n}</dd>{/each}
		<dt title="Housing units within the homes distance of the cluster.">Homes</dt>
		<dd data-testid="cluster-homes">{Math.round(cluster.homes)}</dd>
		<dt title="Homes divided by the acres of the homes area.">Homes per acre</dt>
		<dd data-testid="cluster-density">{cluster.units_per_acre === null ? '-' : cluster.units_per_acre.toFixed(1)}</dd>
		<dt title="Longest straight line inside the cluster shape.">Length</dt>
		<dd>{cluster.length_m} m</dd>
	</dl>
	<h3>Places</h3>
	{#if error}
		<p class="error" role="alert">{error}</p>
	{:else if !places}
		<p class="muted">Loading…</p>
	{:else}
		<ul class="list" data-testid="cluster-places">
			{#each places as p (p.id)}
				<li>
					<span class="name">{p.name}</span>
					<span class="pill {p.status}" title={p.reason_text}>{STATUS_LABEL[p.status] ?? p.status}</span>
					<span class="muted small" title={p.reason_text}>{reasonLabel(p.reason)}</span>
				</li>
			{/each}
		</ul>
	{/if}
</aside>

<style>
	.panel {
		position: absolute;
		z-index: 15;
		background: var(--surface);
		box-shadow: var(--shadow);
		padding: 16px;
		overflow-y: auto;
		left: 8px;
		right: 8px;
		bottom: 8px;
		max-height: 60%;
		border-radius: var(--radius);
	}
	@media (min-width: 800px) {
		.panel {
			left: auto;
			right: calc(8px + var(--files-w, 0px));
			top: 72px;
			bottom: 12px;
			width: 360px;
			max-height: none;
		}
	}
	.close {
		position: absolute;
		top: 4px;
		right: 4px;
		width: var(--touch);
		padding: 0;
		border: none;
		background: none;
		font-size: 1.6rem;
	}
	.kind {
		color: var(--text-2);
		font-size: 0.85rem;
		margin: 0 0 4px;
		display: flex;
		align-items: center;
		gap: 6px;
	}
	.dot {
		width: 10px;
		height: 10px;
		border-radius: 50%;
		display: inline-block;
	}
	h2 {
		padding-right: 40px;
		margin: 0 0 6px;
	}
	h3 {
		font-size: 1rem;
		margin: 12px 0 4px;
	}
	.facts {
		display: grid;
		grid-template-columns: auto 1fr;
		gap: 2px 12px;
		margin: 0;
	}
	.facts dt {
		color: var(--text-2);
	}
	.facts dd {
		margin: 0;
	}
	.list {
		list-style: none;
		padding: 0;
		margin: 0;
	}
	.list li {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 6px;
		padding: 6px 0;
		border-bottom: 1px solid var(--border);
	}
	.name {
		flex: 1;
		min-width: 50%;
	}
	.pill {
		border-radius: 999px;
		padding: 1px 8px;
		font-size: 0.8rem;
		font-weight: 600;
		border: 1px solid var(--border);
	}
	.pill.open {
		background: var(--campground);
		color: #fff;
		border-color: transparent;
	}
	.pill.closed {
		background: var(--danger);
		color: #fff;
		border-color: transparent;
	}
	.small {
		font-size: 0.8rem;
	}
</style>
