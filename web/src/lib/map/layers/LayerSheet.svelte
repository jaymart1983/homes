<!--
	Layer sheet: the layer chips by group (PLAN.md section 9.3, UI-02).
	S5: this sheet is the only place that turns a layer on or off.
	Owner, 2026-11-18: the top of the sheet (the top snippet of the map page) has the Saved Areas and a pill for each
	layer that is on. A pill opens the options of its layer (for example the event dates).
	A chip is a toggle button (aria-pressed). Each touch target is 44 pixels or more.
-->
<script lang="ts">
	import type { Snippet } from 'svelte';
	import { dismiss } from '../../components/dismiss';
	import type { LayerGroup } from './groups';

	interface Props {
		groups: LayerGroup[];
		ontoggle: (key: string) => void;
		onclose: () => void;
		/** The top part: the Saved Areas and the pills of the layers that are on. */
		top?: Snippet;
	}
	let { groups, ontoggle, onclose, top }: Props = $props();

	const num = new Intl.NumberFormat('en-US');
</script>

<section class="sheet" aria-label="Map layers" data-testid="layer-sheet" use:dismiss={{ onclose, ignore: '[data-testid="layers-chip"]' }}>
	<header>
		<h2>Layers</h2>
		<button class="close" onclick={onclose} aria-label="Close the layer list">×</button>
	</header>
	{#if top}<div class="top" data-testid="layer-top">{@render top()}</div>{/if}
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
	/* Phone: under the bar, so the Areas control at its top stays in place while the content changes. */
	.sheet {
		position: absolute;
		z-index: 16;
		left: 8px;
		right: 8px;
		top: calc(60px + var(--safe-top));
		max-height: calc(100% - 140px - var(--safe-top));
		overflow-y: auto;
		background: var(--surface);
		box-shadow: var(--shadow);
		border-radius: var(--radius);
		padding: 12px 14px 14px;
	}
	@media (min-width: 800px) {
		.sheet {
			left: calc(12px + var(--safe-left));
			right: auto;
			top: calc(64px + var(--safe-top));
			bottom: 12px;
			width: 360px;
			max-height: none;
		}
	}
	.top {
		display: flex;
		flex-direction: column;
		align-items: flex-start;
		gap: 8px;
		padding: 4px 0 10px;
		border-bottom: 1px solid var(--border);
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
