<!--
	Full-screen photo overlay of the listing panel (owner, 2026-11-18). ./Gallery.svelte opens it.
	- A modal dialog element. It shows in the top layer above the page, so the page behind it stays as it is:
	  the map, the File window, the listing panel and each scroll position. The page behind it takes no input.
	- Wide window (./photoOverlay.ts, split): a grid of photo tiles in the left 3/4 (about 4 in each row), and the
	  listing data in a column at the right (./ListingSummary.svelte). Phone (stack): 2 tiles in each row, then the data.
	- Hover on a pointer device: a tile grows to 2 times its size above its neighbours. The grid does not move.
	  The tile grows away from a near edge of the grid. Reduced motion: a small zoom with no animation.
	- The arrow keys, Home and End move the focus ring from tile to tile.
	- A tile opens the lightbox: the large photo at about 92% of the window. The arrows, the arrow keys and a swipe
	  change the photo. The next and the previous large photos load early.
	- Lightbox zoom (./zoom.ts): pinch, a trackpad pinch (wheel with ctrlKey), a double tap or a double click (2x at
	  the point). A drag or a two-finger scroll pans the zoomed photo. A click with no drag at scale 1 closes the
	  lightbox. A click on the backdrop also closes it. A click on the zoomed photo does not close it.
	- Escape closes the lightbox first, then the overlay. The round X closes the overlay. It shows on hover and on
	  focus, and always on a touch screen. Tab stays in the overlay.
	- Each image comes from the signed proxy host only (./links.ts proxyImage).
-->
<script lang="ts">
	import { onMount, tick, untrack } from 'svelte';
	import { proxyImage } from './links';
	import ListingSummary from './ListingSummary.svelte';
	import { gridColumns, gridMove, overlayLayout, preloadOrder, swipeStep, zoomOrigin, type ListingPhoto } from './photoOverlay';
	import { keyStep, stepIndex } from './photoRoll';
	import type { Listing } from './types';
	import { NO_ZOOM, panBy, toggleAt, wheelFactor, zoomAt, type Zoom } from './zoom';

	interface Props {
		listing: Listing | null;
		/** The photos that the panel has: each photo, or only the cover while the list loads. */
		photos: ListingPhoto[];
		total: number;
		index: number;
		/** The photo roll page of one photo, for "Open in new tab". */
		rollHref: (i: number) => string;
		onclose: () => void;
		onreport: () => void;
		onref: (panel: string) => void;
		/** Close the overlay through the normal close path, then run the action. */
		leave: (action: () => void) => void;
		/** Open straight into the lightbox at `index` (a tap on a photo of the panel). */
		lightbox?: boolean;
	}
	let { listing, photos, total, index = $bindable(), rollHref, onclose, onreport, onref, leave, lightbox = false }: Props = $props();

	/** A tap and a second tap in this time are a double tap. */
	const TAP_MS = 300;

	let dlg = $state<HTMLDialogElement | null>(null);
	let grid = $state<HTMLElement | null>(null);
	let frame = $state<HTMLElement | null>(null);
	let winW = $state(1280);
	let loaded = $state<Record<string, boolean>>({});
	/** The lightbox is open. */
	let box = $state(untrack(() => lightbox));
	let z = $state<Zoom>(NO_ZOOM);

	let layout = $derived(overlayLayout(winW));
	let cols = $derived(gridColumns(winW, layout));
	let count = $derived(Math.max(total, photos.length));
	let current = $derived(photos[index] ?? null);
	let low = $derived(proxyImage(current?.medium));
	let big = $derived(proxyImage(current?.large) ?? low);

	onMount(() => {
		dlg?.showModal();
		void tick().then(() => (box ? frame?.focus({ preventScroll: true }) : focusTile(index)));
		return clearTap;
	});

	function tileEl(i: number): HTMLElement | null {
		return grid?.querySelector<HTMLElement>(`[data-i="${i}"]`) ?? null;
	}

	function focusTile(i: number): void {
		const el = tileEl(i);
		if (!el) return;
		el.focus({ preventScroll: true });
		el.scrollIntoView({ block: 'nearest' });
	}

	function openBox(i: number): void {
		index = i;
		z = NO_ZOOM;
		box = true;
		void tick().then(() => frame?.focus({ preventScroll: true }));
	}

	function closeBox(): void {
		clearTap();
		box = false;
		z = NO_ZOOM;
		void tick().then(() => focusTile(index));
	}

	function go(delta: number): void {
		if (count <= 0) return;
		clearTap();
		index = stepIndex(index + delta, 0, count);
		z = NO_ZOOM;
	}

	// The lightbox loads the next and the previous large photo before the person asks for them.
	$effect(() => {
		if (!box) return;
		for (const i of preloadOrder(index, photos.length)) {
			const src = proxyImage(photos[i]?.large) ?? proxyImage(photos[i]?.medium);
			if (!src) continue;
			const img = new Image();
			img.referrerPolicy = 'no-referrer';
			img.src = src;
		}
	});

	/** A hovered tile grows away from a near edge of the grid, so that it stays in view. */
	function aim(e: PointerEvent): void {
		const el = e.currentTarget as HTMLElement;
		if (!grid || e.pointerType !== 'mouse') return;
		el.style.transformOrigin = zoomOrigin(el.getBoundingClientRect(), grid.getBoundingClientRect());
	}

	function focusables(): HTMLElement[] {
		if (!dlg) return [];
		const all = dlg.querySelectorAll<HTMLElement>('a[href], button:not([disabled]), input, select, textarea, [tabindex]');
		return [...all].filter((el) => el.tabIndex >= 0 && el.getClientRects().length > 0);
	}

	function trap(e: KeyboardEvent): void {
		// Keep the focus in the overlay: the last element goes to the first, and back.
		const els = focusables();
		if (!els.length) return;
		const first = els[0];
		const last = els[els.length - 1];
		if (e.shiftKey && (document.activeElement === first || !dlg?.contains(document.activeElement))) {
			e.preventDefault();
			last.focus();
		} else if (!e.shiftKey && document.activeElement === last) {
			e.preventDefault();
			first.focus();
		}
	}

	function onkeydown(e: KeyboardEvent): void {
		if (e.key === 'Tab') return trap(e);
		if (e.key === 'Escape') {
			e.preventDefault();
			e.stopPropagation();
			if (box) closeBox();
			else onclose();
			return;
		}
		const t = e.target as HTMLElement | null;
		if (e.altKey || e.ctrlKey || e.metaKey || t?.closest('input, textarea, select, [contenteditable="true"]')) return;
		if (box) {
			const d = keyStep(e.key);
			if (!d) return;
			e.preventDefault();
			e.stopPropagation();
			go(d);
			return;
		}
		// The grid keys work only while the focus is on the grid, not in the data column.
		if (!t?.closest('[data-grid]')) return;
		const next = gridMove(e.key, index, count, cols);
		if (next === null) return;
		e.preventDefault();
		e.stopPropagation();
		index = next;
		focusTile(next);
	}

	function oncancel(e: Event): void {
		// Escape on the dialog: close the lightbox, or close the overlay through the owner (the history entry goes too).
		e.preventDefault();
		if (box) closeBox();
		else onclose();
	}

	// Pointer gestures of the lightbox frame: tap, double tap, drag, swipe and pinch.
	// The pointers of a gesture. The page shows nothing from this list, so it is a plain Map.
	// eslint-disable-next-line svelte/prefer-svelte-reactivity
	const pts = new Map<number, { x: number; y: number }>();
	let startX = 0;
	let startY = 0;
	let moved = false;
	let multi = false;
	let pinch: { d: number; mx: number; my: number } | null = null;
	let lastTap = { t: 0, x: 0, y: 0 };
	let tapTimer: ReturnType<typeof setTimeout> | null = null;

	function clearTap(): void {
		if (tapTimer) clearTimeout(tapTimer);
		tapTimer = null;
	}

	function pinchOf(): { d: number; mx: number; my: number } {
		const [a, b] = [...pts.values()];
		return { d: Math.hypot(a.x - b.x, a.y - b.y) || 1, mx: (a.x + b.x) / 2, my: (a.y + b.y) / 2 };
	}

	function ondown(e: PointerEvent): void {
		if (e.pointerType === 'mouse' && e.button !== 0) return;
		try {
			frame?.setPointerCapture(e.pointerId);
		} catch {
			// A pointer that is not active cannot be captured. The gesture works without the capture.
		}
		pts.set(e.pointerId, { x: e.clientX, y: e.clientY });
		if (pts.size === 1) {
			startX = e.clientX;
			startY = e.clientY;
			moved = false;
			multi = false;
		} else if (pts.size === 2) {
			multi = true;
			pinch = pinchOf();
		}
	}

	function onmove(e: PointerEvent): void {
		const prev = pts.get(e.pointerId);
		if (!prev || !frame) return;
		const cur = { x: e.clientX, y: e.clientY };
		pts.set(e.pointerId, cur);
		const r = frame.getBoundingClientRect();
		if (pts.size >= 2 && pinch) {
			const p = pinchOf();
			const next = zoomAt(z, p.d / pinch.d, p.mx - r.left, p.my - r.top, r.width, r.height);
			z = panBy(next, p.mx - pinch.mx, p.my - pinch.my, r.width, r.height);
			pinch = p;
			moved = true;
			return;
		}
		if (Math.hypot(cur.x - startX, cur.y - startY) > 6) moved = true;
		if (z.s > 1) z = panBy(z, cur.x - prev.x, cur.y - prev.y, r.width, r.height);
	}

	function onup(e: PointerEvent): void {
		if (!pts.delete(e.pointerId)) return;
		if (pts.size < 2) pinch = null;
		if (pts.size > 0 || multi) return;
		if (moved) {
			// A drag at scale 1 is a swipe. A drag of a zoomed photo is a pan.
			if (z.s <= 1) {
				const d = swipeStep(e.clientX - startX, e.clientY - startY);
				if (d) go(d);
			}
			return;
		}
		const now = performance.now();
		if (now - lastTap.t < TAP_MS && Math.hypot(e.clientX - lastTap.x, e.clientY - lastTap.y) < 30 && frame) {
			// A double tap or a double click: 2x at the point, or back to 1x.
			clearTap();
			lastTap = { t: 0, x: 0, y: 0 };
			const r = frame.getBoundingClientRect();
			z = toggleAt(z, e.clientX - r.left, e.clientY - r.top, r.width, r.height);
			return;
		}
		lastTap = { t: now, x: e.clientX, y: e.clientY };
		// A click on a zoomed photo does not close the lightbox.
		if (z.s > 1) return;
		clearTap();
		tapTimer = setTimeout(() => {
			tapTimer = null;
			if (z.s <= 1) closeBox();
		}, TAP_MS);
	}

	function oncancelpointer(e: PointerEvent): void {
		pts.delete(e.pointerId);
		if (pts.size < 2) pinch = null;
	}

	function onwheel(e: WheelEvent): void {
		if (!frame) return;
		const r = frame.getBoundingClientRect();
		if (e.ctrlKey) {
			// A trackpad pinch on a Mac comes as a wheel event with ctrlKey.
			e.preventDefault();
			z = zoomAt(z, wheelFactor(e.deltaY), e.clientX - r.left, e.clientY - r.top, r.width, r.height);
			return;
		}
		if (z.s > 1) {
			e.preventDefault();
			z = panBy(z, -e.deltaX, -e.deltaY, r.width, r.height);
		}
	}

	// The wheel listener must not be passive, so that a pinch does not zoom the page.
	$effect(() => {
		const el = frame;
		if (!el) return;
		el.addEventListener('wheel', onwheel, { passive: false });
		return () => el.removeEventListener('wheel', onwheel);
	});

	function onbackdrop(e: MouseEvent): void {
		if (e.target === e.currentTarget) closeBox();
	}
</script>

<svelte:window bind:innerWidth={winW} />

<dialog bind:this={dlg} class="ov" data-layout={layout} data-testid="photo-overlay" aria-label="Listing photos" style:--cols={cols} {onkeydown} {oncancel} onclose={onclose}>
	<section class="gridwrap" bind:this={grid} data-grid aria-label="Photos">
		<div class="gbar">
			<span class="count" data-testid="overlay-count">{count} photos</span>
			<!-- The path comes from resolve() in the caller. The query names the photo to show. -->
			<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
			<a class="newtab" href={rollHref(index)} target="_blank" rel="noopener noreferrer" data-testid="overlay-newtab" title="Open in new tab" aria-label="Open in new tab">↗</a>
		</div>
		<div class="grid" data-testid="overlay-thumbs">
			{#each { length: count }, i (i)}
				{@const src = proxyImage(photos[i]?.medium)}
				<button
					type="button"
					class="tile"
					class:on={i === index}
					aria-label={`Photo ${i + 1}`}
					aria-current={i === index ? 'true' : undefined}
					data-i={i}
					disabled={!src}
					tabindex={i === index ? 0 : -1}
					onclick={() => openBox(i)}
					onfocus={() => (index = i)}
					onpointerenter={aim}
				>
					{#if src}<img {src} alt="" loading={i < 12 ? 'eager' : 'lazy'} referrerpolicy="no-referrer" draggable="false" />{/if}
				</button>
			{/each}
		</div>
	</section>

	<aside class="side" aria-label="Listing data">
		{#if listing}
			<ListingSummary {listing} {onreport} {onref} {leave} />
		{/if}
	</aside>

	{#if box}
		<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
		<div class="box" data-testid="photo-lightbox" onclick={onbackdrop}>
			<!-- svelte-ignore a11y_no_noninteractive_tabindex -->
			<div
				class="frame"
				class:zoomed={z.s > 1}
				bind:this={frame}
				role="group"
				aria-roledescription="photo"
				aria-label={`Photo ${index + 1} of ${count}`}
				tabindex="0"
				data-testid="lightbox-frame"
				data-zoom={z.s.toFixed(2)}
				onpointerdown={ondown}
				onpointermove={onmove}
				onpointerup={onup}
				onpointercancel={oncancelpointer}
			>
				<div class="layer" style:transform={`translate(${z.x}px, ${z.y}px) scale(${z.s})`}>
					{#if low}<img class="low" src={low} alt="" referrerpolicy="no-referrer" draggable="false" />{/if}
					{#if big}
						{#key big}
							{@const src = big}
							<img
								class="big"
								class:ready={loaded[src]}
								{src}
								alt={`Listing view ${index + 1}`}
								referrerpolicy="no-referrer"
								draggable="false"
								data-testid="lightbox-photo"
								data-i={index}
								onload={() => (loaded = { ...loaded, [src]: true })}
							/>
						{/key}
					{/if}
				</div>
			</div>
			{#if count > 1}
				<button type="button" class="lnav prev" aria-label="Previous photo" title="Previous (←)" onclick={() => go(-1)}>‹</button>
				<button type="button" class="lnav next" aria-label="Next photo" title="Next (→)" onclick={() => go(1)}>›</button>
			{/if}
			<span class="pos" data-testid="lightbox-pos">{index + 1} / {count}</span>
		</div>
	{/if}

	<button type="button" class="x" aria-label="Close photos" title="Close (Esc)" data-testid="overlay-close" onclick={onclose}>×</button>
</dialog>

<style>
	.ov {
		position: fixed;
		inset: 0;
		width: 100vw;
		height: 100dvh;
		max-width: none;
		max-height: none;
		margin: 0;
		padding: 0;
		border: none;
		background: var(--bg);
		color: var(--text);
		overflow: hidden;
	}
	.ov[open] {
		display: grid;
	}
	.ov::backdrop {
		background: rgb(0 0 0 / 0.6);
	}
	.ov[data-layout='split'] {
		grid-template-columns: minmax(0, 3fr) minmax(0, 1fr);
		grid-template-rows: minmax(0, 1fr);
		grid-template-areas: 'grid side';
	}
	.ov[data-layout='stack'] {
		grid-template-columns: minmax(0, 1fr);
		grid-template-rows: auto auto;
		grid-template-areas:
			'grid'
			'side';
		overflow-y: auto;
		overscroll-behavior: contain;
	}
	.gridwrap {
		grid-area: grid;
		position: relative;
		min-width: 0;
		min-height: 0;
		overflow-y: auto;
		overscroll-behavior: contain;
		padding: 10px 12px 16px;
	}
	.ov[data-layout='stack'] .gridwrap {
		overflow: visible;
		padding: 8px;
	}
	.gbar {
		display: flex;
		align-items: center;
		gap: 8px;
		margin: 0 0 8px;
	}
	.count {
		font-weight: 600;
	}
	.newtab {
		padding: 0 10px;
		border-radius: 999px;
		border: 1px solid var(--border);
		color: var(--text);
		text-decoration: none;
	}
	.grid {
		display: grid;
		grid-template-columns: repeat(var(--cols), minmax(0, 1fr));
		gap: 8px;
	}
	.tile {
		position: relative;
		z-index: 0;
		aspect-ratio: 3 / 2;
		min-height: 0;
		height: auto;
		padding: 0;
		border: none;
		border-radius: 8px;
		background: var(--surface-2);
		overflow: hidden;
		cursor: zoom-in;
		transform-origin: center center;
		/* Shrink first, then drop below the other tiles. */
		transition:
			transform 0.25s ease,
			box-shadow 0.25s ease,
			z-index 0s 0.25s;
	}
	.tile.on {
		box-shadow: 0 0 0 2px var(--accent);
	}
	.tile:focus-visible {
		z-index: 1;
		outline: 3px solid var(--accent);
		outline-offset: 2px;
	}
	.tile img {
		display: block;
		width: 100%;
		height: 100%;
		object-fit: cover;
		user-select: none;
	}
	@media (hover: hover) and (pointer: fine) {
		.tile:not(:disabled):hover {
			z-index: 3;
			transform: scale(2);
			box-shadow: 0 14px 36px rgb(0 0 0 / 0.45);
			transition:
				transform 0.25s ease,
				box-shadow 0.25s ease,
				z-index 0s;
		}
	}
	@media (hover: hover) and (pointer: fine) and (prefers-reduced-motion: reduce) {
		.tile,
		.tile:not(:disabled):hover {
			transition: none;
		}
		.tile:not(:disabled):hover {
			transform: scale(1.3);
		}
	}
	.side {
		grid-area: side;
		min-height: 0;
		overflow-y: auto;
		overscroll-behavior: contain;
		padding: 60px 16px 16px;
		background: var(--surface);
		border-left: 1px solid var(--border);
	}
	.ov[data-layout='stack'] .side {
		overflow: visible;
		padding-top: 12px;
		border-left: none;
		border-top: 1px solid var(--border);
	}
	.box {
		position: absolute;
		inset: 0;
		z-index: 3;
		background: rgb(0 0 0 / 0.88);
	}
	.frame {
		position: absolute;
		left: 4%;
		top: 4%;
		width: 92%;
		height: 92%;
		overflow: hidden;
		touch-action: none;
		cursor: zoom-out;
	}
	.frame.zoomed {
		cursor: grab;
	}
	.frame:focus-visible {
		outline: 2px solid var(--accent);
		outline-offset: 2px;
	}
	.ov[data-layout='stack'] .frame {
		left: 0;
		top: 0;
		width: 100%;
		height: 100%;
	}
	.layer {
		position: absolute;
		inset: 0;
		transform-origin: 0 0;
		will-change: transform;
	}
	.low,
	.big {
		position: absolute;
		inset: 0;
		width: 100%;
		height: 100%;
		object-fit: contain;
		user-select: none;
		pointer-events: none;
	}
	.big {
		opacity: 0;
		transition: opacity 0.15s ease-out;
	}
	.big.ready {
		opacity: 1;
	}
	.lnav {
		position: absolute;
		z-index: 1;
		top: 50%;
		transform: translateY(-50%);
		width: 48px;
		height: 72px;
		padding: 0;
		border: none;
		border-radius: var(--radius);
		background: rgb(0 0 0 / 0.45);
		color: #fff;
		font-size: 2.2rem;
		line-height: 1;
	}
	.prev {
		left: 1%;
	}
	.next {
		right: 1%;
	}
	.pos {
		position: absolute;
		z-index: 1;
		left: 50%;
		bottom: 1.2%;
		transform: translateX(-50%);
		padding: 2px 10px;
		border-radius: 999px;
		background: rgb(0 0 0 / 0.55);
		color: #fff;
		font-size: 0.85rem;
		pointer-events: none;
	}
	.x {
		position: absolute;
		top: 12px;
		right: 12px;
		z-index: 4;
		width: 40px;
		height: 40px;
		min-height: 0;
		padding: 0 0 3px;
		border: none;
		border-radius: 50%;
		background: rgb(0 0 0 / 0.6);
		color: #fff;
		font-size: 1.6rem;
		line-height: 1;
		opacity: 0;
		transition: opacity 0.15s;
	}
	.ov:hover .x,
	.x:focus-visible {
		opacity: 1;
	}
	@media (hover: none) {
		.x {
			opacity: 1;
		}
	}
	@media (prefers-reduced-motion: reduce) {
		.big,
		.x {
			transition: none;
		}
	}
</style>
