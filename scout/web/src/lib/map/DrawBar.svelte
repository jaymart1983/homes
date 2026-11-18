<!--
	The bar of the area draw mode (owner, 2026-11-18): the point count, the Snap / Straight switch, Undo, Finish
	and Cancel. Keys: Escape cancels, Backspace or Ctrl+Z removes the last point, Enter finishes.
-->
<script lang="ts">
	interface Props {
		points: number;
		snap: boolean;
		onsnap: (on: boolean) => void;
		onundo: () => void;
		onfinish: () => void;
		oncancel: () => void;
	}
	let { points, snap, onsnap, onundo, onfinish, oncancel }: Props = $props();

	function onkeydown(e: KeyboardEvent) {
		const t = e.target as HTMLElement | null;
		if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return;
		if (e.key === 'Escape') {
			e.preventDefault();
			oncancel();
		} else if (e.key === 'Backspace' || (e.key.toLowerCase() === 'z' && (e.ctrlKey || e.metaKey))) {
			e.preventDefault();
			onundo();
		} else if (e.key === 'Enter' && points >= 3 && t?.tagName !== 'BUTTON') {
			e.preventDefault();
			onfinish();
		}
	}
</script>

<svelte:window {onkeydown} />

<div class="drawbar" role="group" aria-label="Draw area" data-testid="draw-bar">
	<span title="Click to add points. Click the first point or double-click to finish. Esc cancels.">Draw area · {points} points</span>
	<div class="seg" role="group" aria-label="Segments">
		<button class:on={snap} aria-pressed={snap} onclick={() => onsnap(true)} title="New segments follow a nearby road, path or river">Snap</button>
		<button class:on={!snap} aria-pressed={!snap} onclick={() => onsnap(false)} title="New segments are straight">Straight</button>
	</div>
	<button disabled={points < 1} onclick={onundo} title="Remove the last point (Backspace)">Undo</button>
	<button class="primary" disabled={points < 3} onclick={onfinish}>Finish</button>
	<button onclick={oncancel}>Cancel</button>
</div>

<style>
	.drawbar {
		display: flex;
		align-items: center;
		flex-wrap: wrap;
		gap: 6px;
		background: var(--surface);
		box-shadow: var(--shadow);
		border-radius: var(--radius);
		padding: 4px 4px 4px 12px;
		max-width: 100%;
	}
	.drawbar span {
		font-size: 0.9rem;
		white-space: nowrap;
	}
	.primary {
		background: var(--accent);
		color: var(--accent-text);
		border-color: var(--accent);
	}
	.seg {
		display: inline-flex;
		background: var(--surface-2);
		border-radius: var(--radius);
		padding: 2px;
	}
	.seg button {
		border: none;
		background: none;
		padding: 0 10px;
	}
	.seg button.on {
		background: var(--surface);
		color: var(--accent);
		font-weight: 600;
		box-shadow: var(--shadow);
	}
</style>
