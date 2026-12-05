<!--
	Photo roll of one listing: /listing/<id>/photos?i=<index>. "Open in new tab" of the photo overlay opens it,
	and so does a click with a modifier key on the photo of the listing panel.
	- Header: the cover photo (small), the price, the address, the facts and the status.
	- Main area: the current photo, as large as it fits, with the previous and next arrows.
	  The keys ArrowLeft and ArrowRight also move the roll. The roll wraps at the two ends (photoRoll.ts).
	- Side column (a strip on a phone): all thumbnails. The current thumbnail is marked and scrolled into view.
	- Each image comes from the signed proxy host img.scoutguide.net only (E-7), as in Gallery.svelte.
	- The address bar keeps the index, so a reload shows the same photo. The tab title holds the address.
-->
<script lang="ts">
	import { replaceState } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';
	import { tick } from 'svelte';
	import { api, errorText } from '../../../../lib/api';
	import { count, price } from '../../../../lib/format';
	import { parseId } from '../../../../lib/links/deeplink';
	import { proxyImage } from '../../../../lib/listing/links';
	import { addressLine, keyStep, parseIndex, rollQuery, statusText, stepIndex } from '../../../../lib/listing/photoRoll';
	import type { Listing } from '../../../../lib/listing/types';

	interface Photo {
		seq: number;
		medium: string;
		large: string | null;
	}
	interface PhotoAnswer {
		filter: { passes: boolean; message: string | null };
		proxy_ready: boolean;
		photos: Photo[];
	}

	const id = parseId(page.params.id);
	let listing = $state<Listing | null>(null);
	let photos = $state<Photo[] | null>(null);
	let note = $state('');
	let error = $state('');
	let index = $state(0);
	let thumbs = $state<HTMLElement | null>(null);

	let address = $derived(listing ? addressLine(listing) : '');
	let current = $derived(photos && photos.length ? photos[index] : null);
	let cover = $derived(photos && photos.length ? proxyImage(photos[0].medium) : null);
	let title = $derived(`Photos${address ? ` · ${address}` : ''} · Scout Guide`);

	$effect(() => {
		if (id === null) return;
		const ctrl = new AbortController();
		Promise.all([
			api<Listing>(`/api/listings/${id}`, { signal: ctrl.signal }),
			api<PhotoAnswer>(`/api/listings/${id}/photos`, { signal: ctrl.signal })
		])
			.then(([l, p]) => {
				listing = l;
				const list = p.photos.filter((x) => proxyImage(x.medium));
				if (!p.filter.passes) note = p.filter.message ?? 'Photos outside your filter';
				else if (!p.proxy_ready) note = 'Photo proxy not set up';
				else if (!list.length) note = 'No photos';
				index = parseIndex(page.url.searchParams.get('i'), list.length);
				photos = list;
			})
			.catch((err) => {
				if (!ctrl.signal.aborted) error = errorText(err);
			});
		return () => ctrl.abort();
	});

	// Keep the current thumbnail in view.
	$effect(() => {
		const i = index;
		if (!photos || !thumbs) return;
		void tick().then(() => thumbs?.querySelector(`[data-i="${i}"]`)?.scrollIntoView({ block: 'nearest', inline: 'nearest' }));
	});

	function show(i: number) {
		if (!photos || !photos.length || id === null) return;
		index = stepIndex(i, 0, photos.length);
		// The path comes from resolve(). The query names the photo to show.
		// eslint-disable-next-line svelte/no-navigation-without-resolve
		void Promise.resolve(replaceState(`${resolve('/listing/[id]/photos', { id: String(id) })}${rollQuery(index)}`, {})).catch(() => {});
	}

	function onkey(e: KeyboardEvent) {
		const d = keyStep(e.key);
		if (!d || e.altKey || e.ctrlKey || e.metaKey) return;
		e.preventDefault();
		show(index + d);
	}

	function facts(l: Listing): string {
		return [count(l.beds, 'beds'), count(l.baths, 'baths'), count(l.sqft, 'sq ft')].filter(Boolean).join(' · ');
	}
</script>

<svelte:head><title>{title}</title></svelte:head>
<svelte:window onkeydown={onkey} />

<main class="roll" data-testid="photo-roll">
	{#if id === null}
		<p class="error" role="alert">Listing link not valid</p>
	{:else if error}
		<p class="error" role="alert">{error}</p>
	{:else if !listing || !photos}
		<p class="muted">Loading…</p>
	{:else}
		{@const l = listing}
		<header class="head">
			{#if cover}<img class="cover" src={cover} alt="Front of the listing" referrerpolicy="no-referrer" />{/if}
			<div class="info">
				<p class="line"><strong>{price(l.list_price)}</strong> <span class="muted">{statusText(l.status)}</span></p>
				<p class="line" data-testid="roll-address">{address}</p>
				<p class="line muted">{facts(l)}</p>
			</div>
			{#if photos.length}<p class="pos muted" data-testid="roll-pos">{index + 1} / {photos.length}</p>{/if}
		</header>
		{#if note || !current}
			<p class="muted pad">{note || 'No photos'}</p>
		{:else}
			<div class="body">
				<div class="stage">
					<img
						class="big"
						src={proxyImage(current.large) ?? proxyImage(current.medium)}
						alt={`Listing view ${current.seq + 1}`}
						referrerpolicy="no-referrer"
						data-testid="roll-photo"
						data-i={index}
					/>
					{#if photos.length > 1}
						<button class="nav prev" onclick={() => show(index - 1)} aria-label="Previous photo" title="Previous (←)">‹</button>
						<button class="nav next" onclick={() => show(index + 1)} aria-label="Next photo" title="Next (→)">›</button>
					{/if}
				</div>
				<div class="thumbs" bind:this={thumbs} data-testid="roll-thumbs">
					{#each photos as p, i (p.seq)}
						<button class="thumb" class:on={i === index} aria-current={i === index ? 'true' : undefined} aria-label={`Photo ${i + 1}`} data-i={i} onclick={() => show(i)}>
							<img src={proxyImage(p.medium)} alt="" loading="lazy" referrerpolicy="no-referrer" />
						</button>
					{/each}
				</div>
			</div>
		{/if}
	{/if}
</main>

<style>
	.roll {
		display: flex;
		flex-direction: column;
		height: 100%;
		min-height: 0;
		background: var(--bg);
	}
	.pad,
	.roll > .error,
	.roll > .muted {
		padding: 16px;
	}
	.head {
		display: flex;
		align-items: center;
		gap: 12px;
		padding: 8px 12px;
		background: var(--surface);
		border-bottom: 1px solid var(--border);
	}
	.cover {
		width: 72px;
		height: 48px;
		object-fit: cover;
		border-radius: 6px;
		background: var(--surface-2);
		flex: none;
	}
	.info {
		min-width: 0;
		flex: 1;
	}
	.line {
		margin: 0;
		white-space: nowrap;
		overflow: hidden;
		text-overflow: ellipsis;
		font-size: 0.9rem;
	}
	.pos {
		margin: 0;
		flex: none;
		font-size: 0.9rem;
	}
	.body {
		flex: 1;
		min-height: 0;
		display: flex;
	}
	.stage {
		position: relative;
		flex: 1;
		min-width: 0;
		display: flex;
		align-items: center;
		justify-content: center;
		background: #000;
	}
	.big {
		display: block;
		max-width: 100%;
		max-height: 100%;
		width: 100%;
		height: 100%;
		object-fit: contain;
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
		background: rgba(0, 0, 0, 0.45);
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
	.thumbs {
		flex: none;
		width: 168px;
		overflow-y: auto;
		display: flex;
		flex-direction: column;
		gap: 6px;
		padding: 6px;
		background: var(--surface);
		border-left: 1px solid var(--border);
	}
	.thumb {
		flex: none;
		padding: 0;
		min-height: 0;
		border: 3px solid transparent;
		border-radius: 8px;
		background: none;
	}
	.thumb.on {
		border-color: var(--accent);
	}
	.thumb img {
		display: block;
		width: 100%;
		aspect-ratio: 3 / 2;
		object-fit: cover;
		border-radius: 5px;
		background: var(--surface-2);
	}
	@media (max-width: 799px) {
		.body {
			flex-direction: column;
		}
		.thumbs {
			width: auto;
			flex-direction: row;
			overflow-x: auto;
			overflow-y: hidden;
			border-left: none;
			border-top: 1px solid var(--border);
		}
		.thumb {
			width: 96px;
		}
	}
</style>
