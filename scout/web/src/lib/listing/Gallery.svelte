<!--
	Photo grid of the listing panel (subsystem-listings.md 7.1, row L10, owner 2026-11-18).
	- Photos show only for a listing that passes listings.detail_filter. The server signs no URL for other listings.
	- Each image comes from the signed proxy host img.scoutguide.net only (E-7). The page checks the host again.
	- A grid of all photos: 4 tiles in each row (3 on a phone). The grid shows each tile. The panel scrolls.
	  The first 12 photos load at once. The other photos load when they come near the view.
	- Hover on a pointer device: the hovered tile gets an accent outline, and a large preview shows above it after
	  120 ms, with a gap so that it never covers the tile (below the tile with no room above). The preview has the
	  width of the photo area. It moves at once to the next hovered tile. It floats over the page, so the panel does
	  not clip it. It shows the large photo, with the tile photo under it while the large photo loads.
	- The arrow keys move the focus from tile to tile. Keyboard focus gets the same outline.
	- A tap on a tile opens the full-screen photo overlay (./PhotoOverlay.svelte) in the lightbox at that photo.
	  Closing the lightbox shows the overlay grid. The overlay adds a history entry, so the Back button closes it.
	  The page behind it does not change. A click with a modifier key (or a middle click) on a tile opens the
	  photo roll page /listing/<id>/photos?i=<index> in a new tab.
	- Images use referrerpolicy="no-referrer".
-->
<script lang="ts">
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';
	import { onDestroy, tick } from 'svelte';
	import { api, errorText } from '../api';
	import { proxyImage } from './links';
	import { PREVIEW_GAP, previewPlace, previewRatio } from './peek';
	import PhotoOverlay from './PhotoOverlay.svelte';
	import RatingBadge from './RatingBadge.svelte';
	import { gridMove, isPlainClick, paneColumns, type ListingPhoto } from './photoOverlay';
	import { rollQuery } from './photoRoll';
	import type { Listing, PhotoSummary } from './types';

	interface Props {
		listingId: number;
		summary: PhotoSummary | null | undefined;
		/** The listing for the data column of the photo overlay. */
		listing?: Listing | null;
		/** The area report of the listing panel. */
		onreport?: () => void;
		/** A research ref opens its panel in the listing panel. */
		onref?: (panel: string) => void;
	}
	let { listingId, summary, listing = null, onreport, onref }: Props = $props();

	/** The wait before the preview shows, in ms. */
	const PREVIEW_MS = 120;

	let photos = $state<ListingPhoto[] | null>(null);
	let index = $state(0);
	let error = $state('');
	let winW = $state(1280);
	let winH = $state(800);
	let wrap = $state<HTMLElement | null>(null);

	let cover = $derived(proxyImage(summary?.cover?.medium));
	let total = $derived(photos?.length ?? summary?.count ?? 0);
	/** The photos for the grid and the overlay: each photo, or the cover while the list loads. */
	let known = $derived(photos ?? (summary?.cover ? [summary.cover] : []));
	let cols = $derived(paneColumns(winW));
	let ready = $derived(!!summary && summary.count > 0 && summary.passes_filter && summary.proxy_ready && !!cover);

	function rollLink(i: number): string {
		return `${resolve('/listing/[id]/photos', { id: String(listingId) })}${rollQuery(i)}`;
	}

	// Load the signed URLs of each photo, so that the grid shows them all.
	$effect(() => {
		const id = listingId;
		photos = null;
		index = 0;
		error = '';
		if (!ready) return;
		const ctrl = new AbortController();
		api<{ photos: ListingPhoto[] }>(`/api/listings/${id}/photos`, { signal: ctrl.signal })
			.then((r) => (photos = r.photos.filter((p) => proxyImage(p.medium))))
			.catch((err) => {
				if (!ctrl.signal.aborted) error = errorText(err);
			});
		return () => ctrl.abort();
	});

	// The large preview of the hovered tile (pointer devices only).
	let preview = $state<{ i: number; left: number; top: number; width: number; height: number } | null>(null);
	let previewLoaded = $state<Record<string, boolean>>({});
	let pending: { i: number; el: HTMLElement } | null = null;
	let previewTimer: ReturnType<typeof setTimeout> | null = null;

	function canHover(): boolean {
		return typeof matchMedia === 'function' && matchMedia('(hover: hover) and (pointer: fine)').matches;
	}

	/** The large photos that the preview loaded early, by URL. The page shows nothing from this list. */
	// eslint-disable-next-line svelte/prefer-svelte-reactivity
	const early = new Map<string, HTMLImageElement>();

	/** Load the large photos of a tile and of its neighbours early, so that the preview swap is instant. */
	function warm(i: number): void {
		for (const j of [i, i + 1, i - 1, i + cols, i - cols]) {
			if (j < 0 || j >= total) continue;
			const src = proxyImage(known[j]?.large);
			if (!src || early.has(src)) continue;
			const img = new Image();
			img.referrerPolicy = 'no-referrer';
			img.src = src;
			early.set(src, img);
		}
	}

	/**
	 * The ratio of the preview box: the ratio of the large photo when it is loaded, else the ratio of the tile photo.
	 * The box gets its size one time for each tile. It does not change when the large photo arrives (owner bug).
	 */
	function ratioOf(i: number, el: HTMLElement): number {
		const big = proxyImage(known[i]?.large);
		const img = big ? early.get(big) : undefined;
		if (img?.complete && img.naturalWidth) return previewRatio(img.naturalWidth, img.naturalHeight);
		const tile = el.querySelector('img');
		return previewRatio(tile?.naturalWidth ?? 0, tile?.naturalHeight ?? 0);
	}

	function place(i: number, el: HTMLElement): void {
		if (!wrap) return;
		preview = { i, ...previewPlace(el.getBoundingClientRect(), wrap.getBoundingClientRect(), winW, winH, PREVIEW_GAP, ratioOf(i, el)) };
	}

	function hoverTile(i: number, e: PointerEvent): void {
		if (e.pointerType !== 'mouse' || !canHover()) return;
		const el = e.currentTarget as HTMLElement;
		warm(i);
		// A preview that shows moves at once. The first preview waits a little, so a sweep shows none.
		if (preview) {
			if (preview.i !== i) place(i, el);
			return;
		}
		pending = { i, el };
		if (previewTimer) return;
		previewTimer = setTimeout(() => {
			previewTimer = null;
			if (pending) place(pending.i, pending.el);
		}, PREVIEW_MS);
	}

	function hidePreview(): void {
		if (previewTimer) clearTimeout(previewTimer);
		previewTimer = null;
		pending = null;
		preview = null;
	}

	// A scroll of the panel or the page moves the tiles. The preview hides.
	$effect(() => {
		if (!preview) return;
		document.addEventListener('scroll', hidePreview, { capture: true, passive: true });
		return () => document.removeEventListener('scroll', hidePreview, { capture: true });
	});

	let previewPhoto = $derived(preview ? known[preview.i] : null);
	let previewLow = $derived(proxyImage(previewPhoto?.medium));
	let previewBig = $derived(proxyImage(previewPhoto?.large) ?? previewLow);

	function tileEl(i: number): HTMLElement | null {
		return wrap?.querySelector<HTMLElement>(`[data-i="${i}"]`) ?? null;
	}

	function onkey(e: KeyboardEvent): void {
		if (e.altKey || e.ctrlKey || e.metaKey) return;
		const next = gridMove(e.key, index, total, cols);
		if (next === null) return;
		e.preventDefault();
		index = next;
		const el = tileEl(next);
		el?.focus({ preventScroll: true });
		el?.scrollIntoView({ block: 'nearest' });
	}

	// The photo overlay. It is a client-side layer, not a page: the map and the panels stay as they are.
	let overlay = $state(false);
	/** True when the overlay added its history entry. */
	let pushed = $state(false);
	let closing = false;
	let returnFocus: HTMLElement | null = null;
	let after: (() => void) | null = null;
	let backTimer: ReturnType<typeof setTimeout> | null = null;

	async function openOverlay(): Promise<void> {
		if (overlay) return;
		hidePreview();
		returnFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
		overlay = true;
		try {
			// A history entry with the same URL: the Back button closes the overlay.
			// eslint-disable-next-line svelte/no-navigation-without-resolve
			await goto(page.url.href, { state: { ...page.state, photos: listingId }, shallow: true });
			if (overlay) pushed = true;
			else history.back();
		} catch {
			// The overlay also works with no history entry.
		}
	}

	/** Close the overlay. With a history entry, go back one entry. The state change then closes the overlay. */
	function closeOverlay(then?: () => void): void {
		if (!overlay || closing) return;
		closing = true;
		after = then ?? null;
		if (pushed && page.state.photos === listingId) {
			history.back();
			// The Back step normally closes the overlay at once. This is a safety net.
			backTimer = setTimeout(() => void finish(), 600);
		} else {
			void finish();
		}
	}

	async function finish(): Promise<void> {
		if (backTimer) clearTimeout(backTimer);
		backTimer = null;
		if (!overlay) return;
		overlay = false;
		pushed = false;
		closing = false;
		const el = returnFocus;
		const run = after;
		returnFocus = null;
		after = null;
		await tick();
		const tile = tileEl(index);
		if (el?.isConnected && el.dataset.i === undefined) el.focus({ preventScroll: true });
		else tile?.focus({ preventScroll: true });
		run?.();
	}

	// The Back button: the history entry of the overlay is gone, so close the overlay.
	$effect(() => {
		const st = page.state.photos;
		if (overlay && pushed && st !== listingId) void finish();
	});

	onDestroy(() => {
		hidePreview();
		if (backTimer) clearTimeout(backTimer);
		if (overlay && pushed && page.state.photos === listingId) history.back();
	});

	function ontile(i: number, e: MouseEvent): void {
		// A click with a modifier key keeps the link: the photo roll page in a new tab.
		if (!isPlainClick(e)) return;
		e.preventDefault();
		index = i;
		void openOverlay();
	}
</script>

<svelte:window bind:innerWidth={winW} bind:innerHeight={winH} />

<section class="gallery" data-testid="gallery">
	{#if !summary || summary.count === 0}
		<p class="muted small">No photos for this listing.</p>
	{:else if !summary.passes_filter}
		<p class="muted small" data-testid="photo-filter-note">{summary.message ?? 'Photos outside your filter'} ({summary.count} photos)</p>
	{:else if !summary.proxy_ready || !cover}
		<p class="muted small">The photo proxy is not set up yet. {summary.count} photos wait.</p>
	{:else}
		<div
			class="wrap"
			bind:this={wrap}
			style:--cols={cols}
			data-testid="gallery-grid"
			role="group"
			aria-label={`${total} photos`}
			onpointerleave={hidePreview}
		>
			{#each { length: total }, i (i)}
				{@const src = proxyImage(known[i]?.medium)}
				<!-- The path comes from resolve(). The query names the photo to show. -->
				<!-- eslint-disable svelte/no-navigation-without-resolve -->
				<a
					class="tile"
					href={rollLink(i)}
					target="_blank"
					rel="noopener noreferrer"
					data-testid="gallery-tile"
					data-i={i}
					aria-label={`Photo ${i + 1} of ${total}`}
					tabindex={i === index ? 0 : -1}
					onclick={(e) => ontile(i, e)}
					onfocus={() => (index = i)}
					onkeydown={onkey}
					onpointerenter={(e) => hoverTile(i, e)}
					onpointerdown={hidePreview}
				>
					{#if src}<img {src} alt={`Listing view ${i + 1}`} loading={i < 12 ? 'eager' : 'lazy'} referrerpolicy="no-referrer" draggable="false" />{/if}
					{#if i === 0}<RatingBadge {listingId} />{/if}
				</a>
				<!-- eslint-enable svelte/no-navigation-without-resolve -->
			{/each}
		</div>
		{#if preview}
			<div class="preview" data-testid="gallery-preview" style:left={`${preview.left}px`} style:top={`${preview.top}px`} style:width={`${preview.width}px`} style:height={`${preview.height}px`} aria-hidden="true">
				{#if previewLow}<img class="low" src={previewLow} alt="" referrerpolicy="no-referrer" />{/if}
				{#if previewBig}
					{#key previewBig}
						{@const src = previewBig}
						<img class="big" class:ready={previewLoaded[src] || !!early.get(src)?.complete} {src} alt="" referrerpolicy="no-referrer" data-testid="gallery-preview-photo" onload={() => (previewLoaded = { ...previewLoaded, [src]: true })} />
					{/key}
				{/if}
			</div>
		{/if}
		{#if overlay}
			<PhotoOverlay
				{listing}
				photos={known}
				{total}
				bind:index
				lightbox
				rollHref={rollLink}
				onclose={() => closeOverlay()}
				onreport={() => closeOverlay(onreport)}
				onref={(panel) => closeOverlay(() => onref?.(panel))}
				leave={(action) => closeOverlay(action)}
			/>
		{/if}
	{/if}
	{#if error}<p class="error" role="alert">{error}</p>{/if}
</section>

<style>
	.gallery {
		margin: 12px 0;
	}
	.wrap {
		display: grid;
		grid-template-columns: repeat(var(--cols), minmax(0, 1fr));
		gap: 4px;
		border-radius: var(--radius);
	}
	.tile {
		position: relative;
		display: block;
		aspect-ratio: 3 / 2;
		border-radius: 6px;
		overflow: hidden;
		background: var(--surface-2);
		cursor: zoom-in;
	}
	.tile img {
		display: block;
		width: 100%;
		height: 100%;
		object-fit: cover;
		user-select: none;
	}
	/* The hovered tile and the focused tile: an accent outline inside the tile, so the scroll area does not clip it. */
	.tile:hover::after,
	.tile:focus-visible::after {
		content: '';
		position: absolute;
		inset: 0;
		border: 3px solid var(--accent);
		border-radius: 6px;
		pointer-events: none;
	}
	.tile:focus-visible {
		outline: none;
	}
	.preview {
		position: fixed;
		z-index: 800;
		overflow: hidden;
		border-radius: var(--radius);
		background: var(--surface-2);
		box-shadow: 0 14px 40px rgb(0 0 0 / 0.4);
		pointer-events: none;
		transition:
			top 0.12s ease-out,
			left 0.12s ease-out;
		animation: preview-in 0.12s ease-out;
	}
	.preview img {
		position: absolute;
		inset: 0;
		width: 100%;
		height: 100%;
		/* The same fit for the tile photo and the large photo, so the swap does not change the framing. */
		object-fit: contain;
	}
	.big {
		opacity: 0;
		transition: opacity 0.12s ease-out;
	}
	.big.ready {
		opacity: 1;
		/* The large photo covers the tile photo under it, also at its edges. */
		background: var(--surface-2);
	}
	@keyframes preview-in {
		from {
			opacity: 0;
		}
	}
	@media (prefers-reduced-motion: reduce) {
		.preview,
		.big {
			transition: none;
			animation: none;
		}
	}
	.small {
		font-size: 0.9rem;
	}
</style>
