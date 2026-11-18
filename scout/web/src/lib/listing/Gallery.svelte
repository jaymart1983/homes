<!--
	Photo gallery of the listing panel (subsystem-listings.md 7.1, row L10, owner 2026-11-18).
	- Photos show only for a listing that passes listings.detail_filter. The server signs no URL for other listings.
	- Each image comes from the signed proxy host img.scoutguide.net only (E-7). The page checks the host again.
	- The panel shows one photo with a left and a right arrow. The arrow keys (when the photo has the focus)
	  and a swipe on a touch screen also change the photo. The photo list wraps at the two ends (./photoRoll.ts).
	- The first move loads the other signed URLs. Before that the panel has the cover photo only.
	- A tap on the photo or on "Show all photos" opens the full-screen photo overlay (./PhotoOverlay.svelte).
	  The overlay adds a history entry, so the Back button closes it. The page behind it does not change.
	  A click with a modifier key (or a middle click) opens the photo roll page /listing/<id>/photos?i=<index> in a new tab.
	- Images use referrerpolicy="no-referrer".
-->
<script lang="ts">
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';
	import { onDestroy, tick } from 'svelte';
	import { api, errorText } from '../api';
	import { proxyImage } from './links';
	import PhotoOverlay from './PhotoOverlay.svelte';
	import { isPlainClick, swipeStep, type ListingPhoto } from './photoOverlay';
	import { keyStep, rollQuery, stepIndex } from './photoRoll';
	import type { Listing, PhotoSummary } from './types';

	interface Props {
		listingId: number;
		summary: PhotoSummary | null | undefined;
		/** The listing for the data column of the photo overlay. */
		listing?: Listing | null;
		onreport?: () => void;
		onresearch?: () => void;
	}
	let { listingId, summary, listing = null, onreport, onresearch }: Props = $props();

	let photos = $state<ListingPhoto[] | null>(null);
	let index = $state(0);
	let busy = $state(false);
	let error = $state('');
	let touchX: number | null = null;
	let touchY = 0;

	let cover = $derived(proxyImage(summary?.cover?.medium));
	let total = $derived(photos?.length ?? summary?.count ?? 0);
	let current = $derived(photos ? proxyImage(photos[index]?.medium) : cover);
	let rollHref = $derived(rollLink(index));
	/** The photos for the overlay: each photo, or the cover while the list loads. */
	let known = $derived(photos ?? (summary?.cover ? [summary.cover] : []));

	function rollLink(i: number): string {
		return `${resolve('/listing/[id]/photos', { id: String(listingId) })}${rollQuery(i)}`;
	}

	$effect(() => {
		void listingId;
		photos = null;
		index = 0;
		error = '';
	});

	/** Load the signed URLs of each photo one time. Return false when the load fails. */
	async function ensure(): Promise<boolean> {
		if (photos) return true;
		if (busy) return false;
		busy = true;
		error = '';
		try {
			const r = await api<{ photos: ListingPhoto[] }>(`/api/listings/${listingId}/photos`);
			photos = r.photos.filter((p) => proxyImage(p.medium));
			return true;
		} catch (err) {
			error = errorText(err);
			return false;
		} finally {
			busy = false;
		}
	}

	async function step(delta: number) {
		if (!(await ensure()) || !photos?.length) return;
		index = stepIndex(index, delta, photos.length);
	}

	function onkey(e: KeyboardEvent) {
		const d = keyStep(e.key);
		if (!d) return;
		e.preventDefault();
		void step(d);
	}

	function ontouchstart(e: TouchEvent) {
		if (e.touches.length !== 1) return;
		touchX = e.touches[0].clientX;
		touchY = e.touches[0].clientY;
	}

	function ontouchend(e: TouchEvent) {
		if (touchX === null) return;
		const t = e.changedTouches[0];
		const d = swipeStep(t.clientX - touchX, t.clientY - touchY);
		touchX = null;
		if (d) void step(d);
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
		returnFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
		overlay = true;
		void ensure();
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
		if (el?.isConnected) el.focus({ preventScroll: true });
		run?.();
	}

	// The Back button: the history entry of the overlay is gone, so close the overlay.
	$effect(() => {
		const st = page.state.photos;
		if (overlay && pushed && st !== listingId) void finish();
	});

	onDestroy(() => {
		if (backTimer) clearTimeout(backTimer);
		if (overlay && pushed && page.state.photos === listingId) history.back();
	});

	function onphoto(e: MouseEvent): void {
		// A click with a modifier key keeps the link: the photo roll page in a new tab.
		if (!isPlainClick(e)) return;
		e.preventDefault();
		void openOverlay();
	}
</script>

<section class="gallery" data-testid="gallery">
	{#if !summary || summary.count === 0}
		<p class="muted small">No photos for this listing.</p>
	{:else if !summary.passes_filter}
		<p class="muted small" data-testid="photo-filter-note">{summary.message ?? 'Photos outside your filter'} ({summary.count} photos)</p>
	{:else if !summary.proxy_ready || !cover}
		<p class="muted small">The photo proxy is not set up yet. {summary.count} photos wait.</p>
	{:else}
		<!-- svelte-ignore a11y_no_noninteractive_tabindex, a11y_no_noninteractive_element_interactions -->
		<div
			class="viewer"
			role="group"
			aria-roledescription="carousel"
			aria-label={`Photo ${index + 1} of ${total}`}
			tabindex="0"
			data-testid="gallery-viewer"
			onkeydown={onkey}
			ontouchstart={ontouchstart}
			ontouchend={ontouchend}
		>
			<!-- The path comes from resolve(). The query names the photo to show. -->
			<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
			<a href={rollHref} target="_blank" rel="noopener noreferrer" data-testid="gallery-photo" title="Show all photos" onclick={onphoto}>
				<img class="cover" src={current ?? cover} alt={`Listing view ${index + 1}`} referrerpolicy="no-referrer" />
			</a>
			{#if total > 1}
				<button type="button" class="arrow prev" aria-label="Previous photo" title="Previous photo" disabled={busy} onclick={() => step(-1)}>‹</button>
				<button type="button" class="arrow next" aria-label="Next photo" title="Next photo" disabled={busy} onclick={() => step(1)}>›</button>
				<span class="pos" data-testid="gallery-pos">{index + 1} / {total}</span>
			{/if}
		</div>
		{#if total > 1}
			<button type="button" class="more" aria-haspopup="dialog" data-testid="gallery-all" onclick={() => openOverlay()}>Show all {total} photos</button>
		{/if}
		{#if overlay}
			<PhotoOverlay
				{listing}
				photos={known}
				{total}
				bind:index
				rollHref={rollLink}
				onclose={() => closeOverlay()}
				onreport={() => closeOverlay(onreport)}
				onresearch={() => closeOverlay(onresearch)}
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
	.viewer {
		position: relative;
		border-radius: var(--radius);
		touch-action: pan-y;
	}
	.viewer:focus-visible {
		outline: 2px solid var(--accent);
		outline-offset: 2px;
	}
	.cover {
		display: block;
		width: 100%;
		aspect-ratio: 3 / 2;
		object-fit: cover;
		border-radius: var(--radius);
		background: var(--surface-2);
	}
	.arrow {
		position: absolute;
		top: 50%;
		transform: translateY(-50%);
		width: 34px;
		height: 34px;
		min-height: 0;
		padding: 0 0 3px;
		border: none;
		border-radius: 50%;
		background: rgb(0 0 0 / 0.5);
		color: #fff;
		font-size: 1.6rem;
		line-height: 1;
	}
	.prev {
		left: 6px;
	}
	.next {
		right: 6px;
	}
	.pos {
		position: absolute;
		right: 8px;
		bottom: 8px;
		padding: 1px 8px;
		border-radius: 999px;
		background: rgb(0 0 0 / 0.55);
		color: #fff;
		font-size: 0.8rem;
	}
	.more {
		margin-top: 8px;
	}
	.small {
		font-size: 0.9rem;
	}
</style>
