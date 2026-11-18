<!-- The AiR dock in place of the nav bar (AIR-PLAN 3.2). Owner: stream S3 (AiR).
	The thread is always visible. Nothing hides it.
	Desktop (800 px and wider): a left column. Drag its right edge to change the width.
	Phone: a bottom sheet. Drag the handle to change the height. A tap on the handle steps the height.
	The dock sets --dock-w (desktop) or --dock-h (phone) on the document root. The map stays clear of the dock. -->
<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import AirThread from './AirThread.svelte';

	const KEY_W = 'scout.airDockW';
	const KEY_H = 'scout.airSheet';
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

	function root(): CSSStyleDeclaration | null {
		return typeof document === 'undefined' ? null : document.documentElement.style;
	}

	function apply(): void {
		const s = root();
		if (!s) return;
		if (phone) {
			s.setProperty('--dock-w', '0px');
			s.setProperty('--dock-h', `${sheetPx}px`);
		} else {
			s.setProperty('--dock-w', `calc(${width}px + var(--safe-left, 0px))`);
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
		if (!phone || frac > 0) return;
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
		class:dragging
		style:height={`${sheetPx}px`}
		data-testid="air-dock"
		onfocusin={onFocusIn}
	>
		<button class="grab" onpointerdown={startHeight} aria-label="Resize AiR" title="Drag to resize" data-testid="air-grab">
			<span></span>
		</button>
		<AirThread />
	</aside>
{:else}
	<aside class="air-dock desk" class:dragging style:width={`calc(${width}px + var(--safe-left, 0px))`} data-testid="air-dock">
		<AirThread />
		<button class="edge" aria-label="Resize AiR" title="Drag to resize" onpointerdown={startWidth} onkeydown={onWidthKey}></button>
	</aside>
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
		transition: height 0.18s ease;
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
	/* Peek: the composer only. */
	.phone.peek :global(.air-thread .bar),
	.phone.peek :global(.air-thread .list) {
		display: none;
	}
</style>
