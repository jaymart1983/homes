<!--
	Photo gallery of the listing panel (subsystem-listings.md 7.1, row L10).
	- Photos show only for a listing that passes listings.detail_filter. The server signs no URL for other listings.
	- Each image comes from the signed proxy host img.scoutguide.net only (E-7). The page checks the host again.
	- The panel shows the cover photo. The person taps "Show all photos" to load the other signed URLs.
	  "Show fewer photos" goes back to the cover photo.
	- A tap on a photo opens the photo roll page /listing/<id>/photos?i=<index> in a new tab.
	- Images use loading="lazy" and referrerpolicy="no-referrer".
-->
<script lang="ts">
	import { resolve } from '$app/paths';
	import { api, errorText } from '../api';
	import { proxyImage } from './links';
	import { rollQuery } from './photoRoll';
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

	let photos = $state<Photo[] | null>(null);
	let busy = $state(false);
	let error = $state('');
	let cover = $derived(proxyImage(summary?.cover?.medium));

	async function showAll() {
		busy = true;
		error = '';
		try {
			const r = await api<{ photos: Photo[] }>(`/api/listings/${listingId}/photos`);
			photos = r.photos.filter((p) => proxyImage(p.medium));
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}
</script>

<section class="gallery" data-testid="gallery">
	{#if !summary || summary.count === 0}
		<p class="muted small">No photos for this listing.</p>
	{:else if !summary.passes_filter}
		<p class="muted small" data-testid="photo-filter-note">{summary.message ?? 'Photos outside your filter'} ({summary.count} photos)</p>
	{:else if !summary.proxy_ready || !cover}
		<p class="muted small">The photo proxy is not set up yet. {summary.count} photos wait.</p>
	{:else if photos}
		<div class="strip">
			{#each photos as p, i (p.seq)}
				<!-- The path comes from resolve(). The query names the photo to show. -->
				<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
				<a href={`${resolve('/listing/[id]/photos', { id: String(listingId) })}${rollQuery(i)}`} target="_blank" rel="noopener noreferrer" data-testid="gallery-photo">
					<img src={proxyImage(p.medium)} alt={`Listing view ${p.seq + 1}`} loading="lazy" referrerpolicy="no-referrer" />
				</a>
			{/each}
		</div>
		<button class="fewer" onclick={() => (photos = null)}>Show fewer photos</button>
	{:else}
		<!-- The path comes from resolve(). The query names the photo to show. -->
		<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
		<a href={`${resolve('/listing/[id]/photos', { id: String(listingId) })}${rollQuery(0)}`} target="_blank" rel="noopener noreferrer" data-testid="gallery-photo">
			<img class="cover" src={cover} alt="Front of the listing" loading="lazy" referrerpolicy="no-referrer" />
		</a>
		{#if summary.count > 1}
			<button onclick={showAll} disabled={busy}>Show all {summary.count} photos</button>
		{/if}
	{/if}
	{#if error}<p class="error" role="alert">{error}</p>{/if}
</section>

<style>
	.gallery {
		margin: 12px 0;
	}
	.cover {
		display: block;
		width: 100%;
		aspect-ratio: 3 / 2;
		object-fit: cover;
		border-radius: var(--radius);
		background: var(--surface-2);
		margin-bottom: 8px;
	}
	.strip {
		display: grid;
		grid-template-columns: repeat(auto-fill, minmax(140px, 1fr));
		gap: 6px;
	}
	.strip img {
		display: block;
		width: 100%;
		aspect-ratio: 3 / 2;
		object-fit: cover;
		border-radius: 6px;
		background: var(--surface-2);
	}
	.fewer {
		margin-top: 8px;
	}
	.small {
		font-size: 0.9rem;
	}
</style>
