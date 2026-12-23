<!--
	Card of one tapped point of an optional layer: crime, air quality or weather (work package OPT-LAYERS).
	Plain text only. The layer note is in the tooltip of the source line.
-->
<script lang="ts">
	import type { OptionalInfo } from './optional';

	interface Props {
		info: OptionalInfo;
		onclose: () => void;
	}

	let { info, onclose }: Props = $props();
</script>

<div class="card" data-testid="optional-info">
	<div class="head">
		<strong>{info.title}</strong>
		<button onclick={onclose} aria-label="Close">×</button>
	</div>
	<dl>
		{#each info.lines as line, i (i)}
			<dt>{line.label}</dt>
			<dd>{line.value}</dd>
		{/each}
	</dl>
	{#if info.layer.attribution}
		<p class="source" title={info.layer.note ?? ''}>Source: {info.layer.attribution}</p>
	{/if}
</div>

<style>
	.card {
		background: var(--surface);
		color: var(--text);
		border-radius: var(--radius);
		box-shadow: var(--shadow);
		padding: 8px 10px;
		max-width: 300px;
		pointer-events: auto;
		font-size: 0.85rem;
	}
	.head {
		display: flex;
		justify-content: space-between;
		align-items: center;
		gap: 8px;
	}
	.head button {
		min-width: 44px;
		min-height: 44px;
		border-radius: var(--radius);
	}
	dl {
		display: grid;
		grid-template-columns: auto 1fr;
		gap: 2px 10px;
		margin: 4px 0;
	}
	dt {
		color: var(--text-2);
	}
	dd {
		margin: 0;
	}
	.source {
		margin: 0;
		font-size: 0.75rem;
		color: var(--text-2);
	}
</style>
