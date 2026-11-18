<!--
	Layer sheet: the layer chips by group (PLAN.md section 9.3, UI-02).
	S5: this sheet is the only place that turns a layer on or off. Each layer that is on gets a pill on the map.
	The filters of a layer (for example the event dates) are in the popover of its pill.
	A chip is a toggle button (aria-pressed). Each touch target is 44 pixels or more.
-->
<script lang="ts">
	import { dismiss } from '../../components/dismiss';
	import type { LayerGroup } from './groups';

	interface Props {
		groups: LayerGroup[];
		ontoggle: (key: string) => void;
		onclose: () => void;
	}
	let { groups, ontoggle, onclose }: Props = $props();

	const num = new Intl.NumberFormat('en-US');
</script>

<section class="sheet" aria-label="Map layers" data-testid="layer-sheet" use:dismiss={{ onclose, ignore: '[data-testid="pill-bar"]' }}>
	<header>
		<h2>Layers</h2>
		<button class="close" onclick={onclose} aria-label="Close the layer list">×</button>
	</header>
	{#each groups as g (g.key)}
		<div class="group" data-group={g.key}>
			<h3>{g.label}</h3>
			{#if g.chips.length}
				<div class="chips" role="group" aria-label={g.label}>
					{#each g.chips as c (c.key)}
						<button
							class="chip"
							class:on={c.on}
							aria-pressed={c.on}
							disabled={c.disabled}
							data-layer={c.key}
							onclick={() => ontoggle(c.key)}
						>
							{#if c.color}<span class="dot" style:background={c.color}></span>{/if}
							{c.label}{c.count !== null ? ` (${num.format(c.count)})` : ''}
						</button>
					{/each}
				</div>
			{/if}
			{#if g.note}<p class="muted small" title={g.hint}>{g.note}</p>{/if}
		</div>
	{/each}
</section>

<style>
	.sheet {
		position: absolute;
		z-index: 16;
		left: 8px;
		right: 8px;
		bottom: 8px;
		max-height: 70%;
		overflow-y: auto;
		background: var(--surface);
		box-shadow: var(--shadow);
		border-radius: var(--radius);
		padding: 12px 14px 14px;
	}
	@media (min-width: 800px) {
		.sheet {
			left: 12px;
			right: auto;
			top: 112px;
			bottom: 12px;
			width: 360px;
			max-height: none;
		}
	}
	header {
		display: flex;
		align-items: center;
		justify-content: space-between;
	}
	h2 {
		margin: 0;
		font-size: 1.1rem;
	}
	h3 {
		margin: 12px 0 6px;
		font-size: 0.9rem;
		color: var(--text-2);
		text-transform: uppercase;
		letter-spacing: 0.04em;
	}
	.close {
		width: var(--touch);
		padding: 0;
		border: none;
		background: none;
		font-size: 1.6rem;
	}
	.chips {
		display: flex;
		flex-wrap: wrap;
		gap: 6px;
	}
	.chip {
		border-radius: 999px;
		padding: 0 12px;
		font-size: 0.9rem;
		display: inline-flex;
		align-items: center;
		gap: 6px;
		max-width: 100%;
	}
	.chip.on {
		border-color: var(--accent);
		color: var(--accent);
		font-weight: 600;
	}
	.chip:disabled {
		opacity: 0.5;
	}
	.dot {
		width: 10px;
		height: 10px;
		border-radius: 50%;
		flex: none;
	}
	.small {
		font-size: 0.85rem;
		margin: 6px 0 0;
	}
</style>
