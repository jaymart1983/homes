<!--
	Full-screen photo overlay of the listing panel (owner, 2026-11-18). ./Gallery.svelte opens it.
	- A modal dialog element. It shows in the top layer above the page, so the page behind it stays as it is:
	  the map, the File window, the listing panel and each scroll position. The page behind it takes no input.
	- Wide window (./photoOverlay.ts, split): the photo at the top left (3/4 of the width and the height),
	  the thumbnail strip under it, and the listing data with the round action buttons in a column at the right.
	- Phone (stack): the photo, the thumbnail strip, then the listing data. The data scrolls.
	- The arrows, the keys ArrowLeft, ArrowRight, Home and End and a swipe change the photo. The list wraps.
	- The current thumbnail is marked and scrolled into view. The thumbnails load lazily.
	- The overlay shows at once with the photos that the panel has. It loads the next and the previous large photo early.
	- The round X closes it. The X shows on hover and on focus, and always on a touch screen. Escape also closes it.
	- Tab stays in the overlay. Each image comes from the signed proxy host only (./links.ts proxyImage).
-->
<script lang="ts">
	import { onMount, tick } from 'svelte';
	import { proxyImage } from './links';
	import ListingSummary from './ListingSummary.svelte';
	import { overlayKey, overlayLayout, preloadOrder, stripScroll, swipeStep, type ListingPhoto } from './photoOverlay';
	import { stepIndex } from './photoRoll';
	import type { Listing } from './types';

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
		onresearch: () => void;
		/** Close the overlay through the normal close path, then run the action. */
		leave: (action: () => void) => void;
	}
	let { listing, photos, total, index = $bindable(), rollHref, onclose, onreport, onresearch, leave }: Props = $props();

	let dlg = $state<HTMLDialogElement | null>(null);
	let stage = $state<HTMLElement | null>(null);
	let strip = $state<HTMLElement | null>(null);
	let winW = $state(1280);
	let loaded = $state<Record<string, boolean>>({});
	let touchX: number | null = null;
	let touchY = 0;

	let layout = $derived(overlayLayout(winW));
	let count = $derived(Math.max(total, photos.length));
	let current = $derived(photos[index] ?? null);
	let low = $derived(proxyImage(current?.medium));
	let big = $derived(proxyImage(current?.large) ?? low);

	onMount(() => {
		dlg?.showModal();
		stage?.focus({ preventScroll: true });
	});

	function show(i: number): void {
		if (count <= 0) return;
		index = stepIndex(i, 0, count);
	}

	// Load the next and the previous large photo before the person asks for them.
	$effect(() => {
		for (const i of preloadOrder(index, photos.length)) {
			const src = proxyImage(photos[i]?.large) ?? proxyImage(photos[i]?.medium);
			if (!src) continue;
			const img = new Image();
			img.referrerPolicy = 'no-referrer';
			img.src = src;
		}
	});

	// Keep the current thumbnail in view. Only the strip scrolls, not the page.
	$effect(() => {
		const i = index;
		void tick().then(() => {
			const el = strip?.querySelector<HTMLElement>(`[data-i="${i}"]`);
			if (!strip || !el) return;
			strip.scrollLeft = stripScroll(el.offsetLeft, el.offsetWidth, strip.scrollLeft, strip.clientWidth);
		});
	});

	function focusables(): HTMLElement[] {
		if (!dlg) return [];
		const all = dlg.querySelectorAll<HTMLElement>('a[href], button:not([disabled]), input, select, textarea, [tabindex]:not([tabindex="-1"])');
		return [...all].filter((el) => el.getClientRects().length > 0);
	}

	function onkeydown(e: KeyboardEvent): void {
		if (e.key === 'Escape') {
			e.preventDefault();
			e.stopPropagation();
			onclose();
			return;
		}
		if (e.key === 'Tab') {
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
			return;
		}
		const t = e.target as HTMLElement | null;
		if (e.altKey || e.ctrlKey || e.metaKey || t?.closest('input, textarea, select, [contenteditable="true"]')) return;
		const next = overlayKey(e.key, index, count);
		if (next === null) return;
		e.preventDefault();
		e.stopPropagation();
		show(next);
	}

	function oncancel(e: Event): void {
		// Escape on the dialog: close through the owner, so that the history entry goes too.
		e.preventDefault();
		onclose();
	}

	function ontouchstart(e: TouchEvent): void {
		if (e.touches.length !== 1) return;
		touchX = e.touches[0].clientX;
		touchY = e.touches[0].clientY;
	}

	function ontouchend(e: TouchEvent): void {
		if (touchX === null) return;
		const t = e.changedTouches[0];
		const d = swipeStep(t.clientX - touchX, t.clientY - touchY);
		touchX = null;
		if (d) show(index + d);
	}
</script>

<svelte:window bind:innerWidth={winW} />

<dialog bind:this={dlg} class="ov" data-layout={layout} data-testid="photo-overlay" aria-label="Listing photos" {onkeydown} {oncancel} onclose={onclose}>
	<!-- svelte-ignore a11y_no_noninteractive_tabindex -->
	<div
		class="stage"
		bind:this={stage}
		role="group"
		aria-roledescription="carousel"
		aria-label={`Photo ${index + 1} of ${count}`}
		tabindex="0"
		data-testid="overlay-stage"
		{ontouchstart}
		{ontouchend}
	>
		{#if low}<img class="low" src={low} alt="" referrerpolicy="no-referrer" />{/if}
		{#if big}
			{#key big}
				{@const src = big}
				<img
					class="big"
					class:ready={loaded[src]}
					{src}
					alt={`Listing view ${index + 1}`}
					referrerpolicy="no-referrer"
					data-testid="overlay-photo"
					data-i={index}
					onload={() => (loaded = { ...loaded, [src]: true })}
				/>
			{/key}
		{/if}
		{#if count > 1}
			<button type="button" class="nav prev" aria-label="Previous photo" title="Previous (←)" onclick={() => show(index - 1)}>‹</button>
			<button type="button" class="nav next" aria-label="Next photo" title="Next (→)" onclick={() => show(index + 1)}>›</button>
		{/if}
		<div class="bar">
			<span class="pos" data-testid="overlay-pos">{index + 1} / {count}</span>
			<!-- The path comes from resolve() in the caller. The query names the photo to show. -->
			<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
			<a class="newtab" href={rollHref(index)} target="_blank" rel="noopener noreferrer" data-testid="overlay-newtab" title="Open in new tab" aria-label="Open in new tab">↗</a>
		</div>
	</div>

	<div class="strip" bind:this={strip} data-testid="overlay-thumbs">
		{#each { length: count }, i (i)}
			{@const p = photos[i]}
			{@const src = proxyImage(p?.medium)}
			<button
				type="button"
				class="thumb"
				class:on={i === index}
				aria-label={`Photo ${i + 1}`}
				aria-current={i === index ? 'true' : undefined}
				data-i={i}
				disabled={!src}
				onclick={() => show(i)}
			>
				{#if src}<img {src} alt="" loading="lazy" referrerpolicy="no-referrer" />{/if}
			</button>
		{/each}
	</div>

	<aside class="side" aria-label="Listing data">
		{#if listing}
			<ListingSummary {listing} {onreport} {onresearch} {leave} />
		{/if}
	</aside>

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
		grid-template-rows: minmax(0, 3fr) minmax(0, 1fr);
		grid-template-areas:
			'stage side'
			'strip side';
	}
	.ov[data-layout='stack'] {
		grid-template-columns: minmax(0, 1fr);
		grid-template-rows: auto auto minmax(0, 1fr);
		grid-template-areas:
			'stage'
			'strip'
			'side';
	}
	.stage {
		grid-area: stage;
		position: relative;
		min-width: 0;
		min-height: 0;
		background: #000;
		touch-action: pan-y;
		overflow: hidden;
	}
	.ov[data-layout='stack'] .stage {
		height: min(52dvh, 75vw);
	}
	.stage:focus-visible {
		outline: 2px solid var(--accent);
		outline-offset: -2px;
	}
	.low,
	.big {
		position: absolute;
		inset: 0;
		width: 100%;
		height: 100%;
		object-fit: contain;
	}
	.big {
		opacity: 0;
		transition: opacity 0.15s ease-out;
	}
	.big.ready {
		opacity: 1;
	}
	.nav {
		position: absolute;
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
		left: 8px;
	}
	.next {
		right: 8px;
	}
	.bar {
		position: absolute;
		left: 8px;
		bottom: 8px;
		display: flex;
		gap: 6px;
		align-items: center;
	}
	.pos,
	.newtab {
		padding: 2px 10px;
		border-radius: 999px;
		background: rgb(0 0 0 / 0.55);
		color: #fff;
		font-size: 0.85rem;
		text-decoration: none;
	}
	.strip {
		grid-area: strip;
		position: relative;
		display: flex;
		gap: 6px;
		padding: 8px;
		overflow-x: auto;
		overflow-y: hidden;
		overscroll-behavior: contain;
		background: var(--surface);
		border-top: 1px solid var(--border);
	}
	.ov[data-layout='stack'] .strip {
		height: 84px;
	}
	.thumb {
		flex: none;
		height: 100%;
		aspect-ratio: 3 / 2;
		min-height: 0;
		padding: 0;
		border: 3px solid transparent;
		border-radius: 8px;
		background: var(--surface-2);
		overflow: hidden;
	}
	.thumb.on {
		border-color: var(--accent);
	}
	.thumb img {
		display: block;
		width: 100%;
		height: 100%;
		object-fit: cover;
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
		padding-top: 12px;
		border-left: none;
	}
	.x {
		position: absolute;
		top: 12px;
		right: 12px;
		z-index: 2;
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
