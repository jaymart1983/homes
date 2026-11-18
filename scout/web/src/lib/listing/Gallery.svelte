<!--
	Photo gallery of the listing panel (subsystem-listings.md 7.1, row L10, owner 2026-11-18).
	- Photos show only for a listing that passes listings.detail_filter. The server signs no URL for other listings.
	- Each image comes from the signed proxy host img.scoutguide.net only (E-7). The page checks the host again.
	- The panel shows one photo with a left and a right arrow. The arrow keys (when the photo has the focus)
	  and a swipe on a touch screen also change the photo. The photo list wraps at the two ends (./photoRoll.ts).
	- The first move loads the other signed URLs. Before that the panel has the cover photo only.
	- "Show all photos" opens a grid of thumbnails, 4 in each row. A tap on a thumbnail selects that photo.
	- A tap on the photo opens the photo roll page /listing/<id>/photos?i=<index> in a new tab.
	- Images use referrerpolicy="no-referrer". The thumbnails use loading="lazy".
-->
<script lang="ts">
	import { resolve } from '$app/paths';
	import { api, errorText } from '../api';
	import { proxyImage } from './links';
	import { keyStep, rollQuery, stepIndex } from './photoRoll';
	import type { PhotoSummary } from './types';

	interface Photo {
		seq: number;
		medium: string;
		large: string | null;
	}

	interface Props {
		listingId: number;
		summary: PhotoSummary | null | undefined;
	}
	let { listingId, summary }: Props = $props();

	/** A swipe moves the photo when the finger moves this many pixels sideways. */
	const SWIPE_PX = 40;

	let photos = $state<Photo[] | null>(null);
	let index = $state(0);
	let grid = $state(false);
	let busy = $state(false);
	let error = $state('');
	let touchX: number | null = null;
	let touchY = 0;

	let cover = $derived(proxyImage(summary?.cover?.medium));
	let total = $derived(photos?.length ?? summary?.count ?? 0);
	let current = $derived(photos ? proxyImage(photos[index]?.medium) : cover);
	let rollHref = $derived(`${resolve('/listing/[id]/photos', { id: String(listingId) })}${rollQuery(index)}`);

	$effect(() => {
		void listingId;
		photos = null;
		index = 0;
		grid = false;
		error = '';
	});

	/** Load the signed URLs of each photo one time. Return false when the load fails. */
	async function ensure(): Promise<boolean> {
		if (photos) return true;
		if (busy) return false;
		busy = true;
		error = '';
		try {
			const r = await api<{ photos: Photo[] }>(`/api/listings/${listingId}/photos`);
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

	async function toggleGrid() {
		if (!grid && !(await ensure())) return;
		grid = !grid;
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
		const dx = t.clientX - touchX;
		const dy = t.clientY - touchY;
		touchX = null;
		// A mostly sideways move is a swipe. A swipe to the left shows the next photo.
		if (Math.abs(dx) >= SWIPE_PX && Math.abs(dx) > Math.abs(dy)) void step(dx < 0 ? 1 : -1);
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
			<a href={rollHref} target="_blank" rel="noopener noreferrer" data-testid="gallery-photo">
				<img class="cover" src={current ?? cover} alt={`Listing view ${index + 1}`} referrerpolicy="no-referrer" />
			</a>
			{#if total > 1}
				<button type="button" class="arrow prev" aria-label="Previous photo" title="Previous photo" disabled={busy} onclick={() => step(-1)}>‹</button>
				<button type="button" class="arrow next" aria-label="Next photo" title="Next photo" disabled={busy} onclick={() => step(1)}>›</button>
				<span class="pos" data-testid="gallery-pos">{index + 1} / {total}</span>
			{/if}
		</div>
		{#if total > 1}
			<button type="button" class="more" aria-expanded={grid} disabled={busy} onclick={toggleGrid}>
				{grid ? 'Hide photos' : `Show all ${total} photos`}
			</button>
		{/if}
		{#if grid && photos}
			<div class="thumbs" data-testid="gallery-thumbs">
				{#each photos as p, i (p.seq)}
					<button type="button" class="thumb" class:on={i === index} aria-label={`Photo ${i + 1}`} aria-current={i === index} data-i={i} onclick={() => (index = i)}>
						<img src={proxyImage(p.medium)} alt="" loading="lazy" referrerpolicy="no-referrer" />
					</button>
				{/each}
			</div>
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
	.thumbs {
		display: grid;
		grid-template-columns: repeat(4, 1fr);
		gap: 4px;
		margin-top: 8px;
	}
	.thumb {
		min-height: 0;
		padding: 0;
		border: 2px solid transparent;
		border-radius: 6px;
		background: none;
		overflow: hidden;
	}
	.thumb.on {
		border-color: var(--accent);
	}
	.thumb img {
		display: block;
		width: 100%;
		aspect-ratio: 1;
		object-fit: cover;
		background: var(--surface-2);
	}
	.small {
		font-size: 0.9rem;
	}
</style>
