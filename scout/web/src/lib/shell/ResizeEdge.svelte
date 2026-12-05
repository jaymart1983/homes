<!--
	A drag handle on the inner edge of a side panel (owner, 2026-11-18). edge "left": the panel sits at the right of
	the map, so a drag to the left makes it wider. edge "right": the panel sits at the left.
	The parent gives the current width, the limits and onwidth. Arrow keys change the width by 24 px.
	The handle shows on a desktop only. A phone shows the panels as bottom sheets.
-->
<script lang="ts">
	import { widths } from './widths.svelte';

	interface Props {
		edge: 'left' | 'right';
		width: number;
		min: number;
		max: number;
		onwidth: (px: number) => void;
		label: string;
	}
	let { edge, width, min, max, onwidth, label }: Props = $props();

	const clamp = (v: number) => Math.round(Math.min(max, Math.max(min, v)));

	function start(e: PointerEvent): void {
		e.preventDefault();
		const el = e.currentTarget as HTMLElement;
		el.setPointerCapture(e.pointerId);
		const x0 = e.clientX;
		const w0 = width;
		widths.dragging = true;
		const move = (ev: PointerEvent) => {
			const dx = ev.clientX - x0;
			onwidth(clamp(edge === 'left' ? w0 - dx : w0 + dx));
		};
		const up = () => {
			el.removeEventListener('pointermove', move);
			el.removeEventListener('pointerup', up);
			el.removeEventListener('pointercancel', up);
			widths.dragging = false;
		};
		el.addEventListener('pointermove', move);
		el.addEventListener('pointerup', up);
		el.addEventListener('pointercancel', up);
	}

	function key(e: KeyboardEvent): void {
		if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
		e.preventDefault();
		const wider = (e.key === 'ArrowLeft') === (edge === 'left');
		onwidth(clamp(width + (wider ? 24 : -24)));
	}
</script>

<button
	type="button"
	class="edge {edge}"
	data-testid="resize-edge"
	aria-label={label}
	title="Drag to resize"
	onpointerdown={start}
	onkeydown={key}
></button>

<style>
	.edge {
		position: absolute;
		z-index: 6;
		top: 12px;
		bottom: 12px;
		width: 10px;
		height: auto;
		min-height: 0;
		padding: 0;
		border: none;
		border-radius: 5px;
		background: transparent;
		box-shadow: none;
		cursor: col-resize;
		touch-action: none;
	}
	.edge.left {
		left: 0;
	}
	.edge.right {
		right: 0;
	}
	.edge::after {
		content: '';
		position: absolute;
		top: 50%;
		left: 3px;
		width: 4px;
		height: 36px;
		margin-top: -18px;
		border-radius: 2px;
		background: var(--border);
		opacity: 0;
		transition: opacity 0.15s;
	}
	.edge:hover::after,
	.edge:focus-visible::after {
		opacity: 1;
		background: var(--accent);
	}
	.edge:focus-visible {
		outline: none;
	}
	@media (max-width: 799px) {
		.edge {
			display: none;
		}
	}
</style>
