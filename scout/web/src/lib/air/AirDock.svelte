<!-- The AiR dock in place of the nav bar (AIR-PLAN 3.2). Owner: stream S3 (AiR).
	The thread stays mounted. A fold hides it but keeps its stream.
	Desktop (800 px and wider): a left column. Drag its right edge to change the width.
	Phone: a bottom sheet. Drag the handle to change the height. A tap on the handle steps the height.
	The dock sets --dock-w (desktop) or --dock-h (phone) on the document root. The map stays clear of the dock.
	While a File is open, the dock folds: a thin rail at the left edge (desktop), or the handle only (phone).
	A click on the rail or the handle opens it again. It unfolds when the File closes, unless the person folded it. -->
<script lang="ts">
	import { onDestroy, onMount, untrack } from 'svelte';
	import { filesStore } from '../files/files.svelte';
	import AirThread from './AirThread.svelte';

	const KEY_W = 'scout.airDockW';
	const KEY_H = 'scout.airSheet';
	const KEY_F = 'scout.airFolded';
	/** The width of the folded rail (desktop). */
	const RAIL = 36;
	/** The folded sheet (phone): the handle only. */
	const HANDLE = 'calc(22px + var(--safe-bottom, 0px))';
	const MIN_W = 300;
	const MAX_W = 560;
	const DEF_W = 380;
	/** The lowest sheet height: the handle and the composer. */
	const PEEK = 112;

	let phone = $state(false);
	let width = $state(DEF_W);
	/** Sheet height as a fraction of the window height. 0 is the peek height. */
	let frac = $state(0.42);
	let dragging = $state(false);
	let vh = $state(800);
	let query: MediaQueryList | null = null;

	let sheetPx = $derived(frac <= 0 ? PEEK : Math.max(PEEK, Math.round(frac * vh)));

	/** The person folded the dock with its fold button (desktop). */
	let manual = $state(false);
	/** The person opened the dock again while a File is open. */
	let reopened = $state(false);
	const fileOpen = $derived(filesStore.openId !== null);
	const folded = $derived((!phone && manual) || (fileOpen && !reopened));
	let sheetCss = $derived(folded ? HANDLE : `${sheetPx}px`);
	let deskW = $derived(`calc(${folded ? RAIL : width}px + var(--safe-left, 0px))`);

	// A File opens or closes: the dock follows it again.
	$effect(() => {
		void fileOpen;
		reopened = false;
	});

	$effect(() => {
		void folded;
		untrack(apply);
	});

	function fold(): void {
		manual = true;
		reopened = false;
		save(KEY_F, 1);
	}

	function unfold(): void {
		manual = false;
		if (fileOpen) reopened = true;
		save(KEY_F, 0);
	}

	function root(): CSSStyleDeclaration | null {
		return typeof document === 'undefined' ? null : document.documentElement.style;
	}

	function apply(): void {
		const s = root();
		if (!s) return;
		if (phone) {
			s.setProperty('--dock-w', '0px');
			s.setProperty('--dock-h', sheetCss);
		} else {
			s.setProperty('--dock-w', deskW);
			s.setProperty('--dock-h', '0px');
		}
	}

	function onMedia(): void {
		phone = !!query?.matches;
		vh = window.innerHeight;
		apply();
	}

	function read(key: string): number | null {
		try {
			const v = Number(localStorage.getItem(key));
			return Number.isFinite(v) && localStorage.getItem(key) !== null ? v : null;
		} catch {
			return null;
		}
	}

	function save(key: string, value: number): void {
		try {
			localStorage.setItem(key, String(value));
		} catch {
			// Storage can be off. The value stays for this page only.
		}
	}

	onMount(() => {
		const w = read(KEY_W);
		if (w !== null) width = Math.min(MAX_W, Math.max(MIN_W, w));
		const h = read(KEY_H);
		if (h !== null) frac = Math.min(0.88, Math.max(0, h));
		manual = read(KEY_F) === 1;
		query = window.matchMedia('(max-width: 799px)');
		query.addEventListener('change', onMedia);
		window.addEventListener('resize', onMedia);
		onMedia();
	});

	onDestroy(() => {
		query?.removeEventListener('change', onMedia);
		if (typeof window !== 'undefined') window.removeEventListener('resize', onMedia);
		const s = root();
		s?.removeProperty('--dock-w');
		s?.removeProperty('--dock-h');
	});

	// Desktop: drag the right edge.
	function startWidth(e: PointerEvent): void {
		e.preventDefault();
		const el = e.currentTarget as HTMLElement;
		el.setPointerCapture(e.pointerId);
		dragging = true;
		const move = (ev: PointerEvent) => {
			width = Math.min(MAX_W, Math.max(MIN_W, ev.clientX));
		};
		const up = () => {
			dragging = false;
			el.removeEventListener('pointermove', move);
			el.removeEventListener('pointerup', up);
			el.removeEventListener('pointercancel', up);
			save(KEY_W, width);
			apply();
		};
		el.addEventListener('pointermove', move);
		el.addEventListener('pointerup', up);
		el.addEventListener('pointercancel', up);
	}

	function onWidthKey(e: KeyboardEvent): void {
		if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
		e.preventDefault();
		width = Math.min(MAX_W, Math.max(MIN_W, width + (e.key === 'ArrowRight' ? 20 : -20)));
		save(KEY_W, width);
		apply();
	}

	// Phone: drag the handle. A short tap steps peek, half, tall.
	const STEPS = [0, 0.42, 0.85];

	function startHeight(e: PointerEvent): void {
		if (folded) {
			unfold();
			return;
		}
		const el = e.currentTarget as HTMLElement;
		el.setPointerCapture(e.pointerId);
		const y0 = e.clientY;
		const h0 = sheetPx;
		let moved = false;
		dragging = true;
		const move = (ev: PointerEvent) => {
			if (Math.abs(ev.clientY - y0) > 6) moved = true;
			if (!moved) return;
			const h = Math.min(vh * 0.88, Math.max(PEEK, h0 + (y0 - ev.clientY)));
			frac = h <= PEEK + 4 ? 0 : h / vh;
		};
		const up = () => {
			dragging = false;
			el.removeEventListener('pointermove', move);
			el.removeEventListener('pointerup', up);
			el.removeEventListener('pointercancel', up);
			if (!moved) {
				const at = STEPS.findIndex((s) => s > frac + 0.01);
				frac = at < 0 ? 0 : STEPS[at];
			}
			save(KEY_H, frac);
			apply();
		};
		el.addEventListener('pointermove', move);
		el.addEventListener('pointerup', up);
		el.addEventListener('pointercancel', up);
	}

	/** Phone: open the sheet to half height when the person starts to type in the peek state. */
	function onFocusIn(e: FocusEvent): void {
		if (!phone || folded || frac > 0) return;
		if ((e.target as HTMLElement | null)?.tagName === 'TEXTAREA') {
			frac = STEPS[1];
			save(KEY_H, frac);
			apply();
		}
	}
</script>

{#if phone}
	<aside
		class="air-dock phone"
		class:peek={frac <= 0}
		class:folded
		class:dragging
		style:height={sheetCss}
		data-testid="air-dock"
		data-folded={folded}
		onfocusin={onFocusIn}
	>
		<button
			class="grab"
			onpointerdown={startHeight}
			aria-label={folded ? 'Open AiR' : 'Resize AiR'}
			title={folded ? 'Open AiR' : 'Drag to resize'}
			data-testid="air-grab"
		>
			<span></span>
		</button>
		<div class="body" inert={folded}><AirThread /></div>
	</aside>
{:else}
	<aside class="air-dock desk" class:dragging class:folded style:width={deskW} data-testid="air-dock" data-folded={folded}>
		<div class="body" inert={folded} style:width={`${width}px`}><AirThread /></div>
		{#if folded}
			<button type="button" class="rail" data-testid="air-rail" aria-label="Open AiR" title="Open AiR" onclick={unfold}>AiR</button>
		{:else}
			<button class="edge" aria-label="Resize AiR" title="Drag to resize" onpointerdown={startWidth} onkeydown={onWidthKey}></button>
		{/if}
	</aside>
	<button
		type="button"
		class="fold"
		class:dragging
		style:left={`calc(${deskW} - 14px)`}
		data-testid="air-fold"
		aria-label={folded ? 'Open AiR' : 'Collapse AiR'}
		title={folded ? 'Open' : 'Collapse'}
		onclick={folded ? unfold : fold}
	>
		<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"
			><path
				d={folded ? 'M6 3l5 5-5 5' : 'M10 3L5 8l5 5'}
				fill="none"
				stroke="currentColor"
				stroke-width="2"
				stroke-linecap="round"
				stroke-linejoin="round"
			/></svg
		>
	</button>
{/if}

<style>
	.desk {
		position: fixed;
		top: 0;
		bottom: 0;
		left: 0;
		z-index: 20;
		background: var(--surface);
		border-right: 1px solid var(--border);
		display: flex;
		flex-direction: column;
		padding-top: var(--safe-top, 0px);
		padding-left: var(--safe-left, 0px);
		overflow: hidden;
		transition: width 0.2s ease;
	}
	.desk.dragging {
		transition: none;
	}
	.body {
		flex: 1;
		min-height: 0;
		display: flex;
		flex-direction: column;
		transition: opacity 0.2s ease;
	}
	.folded .body {
		opacity: 0;
		pointer-events: none;
	}
	/* The folded rail: the same look as the Files tab at the right edge. */
	.rail {
		position: absolute;
		top: 0;
		bottom: 0;
		left: var(--safe-left, 0px);
		width: 36px;
		height: auto;
		min-height: 0;
		padding: calc(16px + var(--safe-top, 0px)) 0 0;
		border: none;
		border-radius: 0;
		background: transparent;
		box-shadow: none;
		writing-mode: vertical-rl;
		display: flex;
		align-items: center;
		justify-content: flex-start;
		font-weight: 600;
		color: var(--text);
	}
	.rail:hover {
		color: var(--accent);
	}
	.fold {
		position: fixed;
		z-index: 21;
		top: 50%;
		transform: translateY(-50%);
		width: 28px;
		height: 28px;
		min-height: 28px;
		padding: 0;
		border-radius: 50%;
		display: grid;
		place-items: center;
		background: var(--surface);
		color: var(--text-2);
		border: 1px solid var(--border);
		box-shadow: var(--shadow);
		transition: left 0.2s ease;
	}
	.fold.dragging {
		transition: none;
	}
	.fold:hover {
		color: var(--accent);
		border-color: var(--accent);
	}
	.edge {
		position: absolute;
		top: 0;
		bottom: 0;
		right: -4px;
		width: 8px;
		height: auto;
		min-height: 0;
		padding: 0;
		border: none;
		border-radius: 0;
		background: transparent;
		box-shadow: none;
		cursor: col-resize;
		z-index: 2;
		touch-action: none;
	}
	.edge:hover,
	.edge:focus-visible,
	.dragging .edge {
		background: linear-gradient(to right, transparent 3px, var(--accent) 3px, var(--accent) 5px, transparent 5px);
		outline: none;
	}
	.dragging {
		user-select: none;
	}
	.phone {
		position: fixed;
		left: 0;
		right: 0;
		bottom: 0;
		z-index: 30;
		background: var(--surface);
		border-top: 1px solid var(--border);
		border-radius: 16px 16px 0 0;
		box-shadow: 0 -4px 18px rgba(0, 0, 0, 0.12);
		display: flex;
		flex-direction: column;
		overflow: hidden;
		transition: height 0.2s ease;
	}
	.phone.folded .body {
		display: none;
	}
	.phone.dragging {
		transition: none;
	}
	.grab {
		flex: none;
		display: grid;
		place-items: center;
		height: 20px;
		min-height: 20px;
		width: 100%;
		padding: 0;
		border: none;
		border-radius: 0;
		background: transparent;
		cursor: grab;
		touch-action: none;
	}
	.grab span {
		width: 40px;
		height: 4px;
		border-radius: 2px;
		background: var(--border);
	}
	@media (prefers-reduced-motion: reduce) {
		.desk,
		.phone,
		.body,
		.fold {
			transition: none;
		}
	}
	/* Peek: the composer only. */
	.phone.peek :global(.air-thread .bar),
	.phone.peek :global(.air-thread .list) {
		display: none;
	}
</style>
