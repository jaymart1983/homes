<!--
	Photos of the place card (Google Places photos, branch places-photos). Rules in ./photos.ts.
	- The card asks once when it opens. A map pin asks for nothing.
	- Each image comes from the app origin. The browser sends no request to a Google host.
	- One photo with a left and a right arrow, as in the listing panel. The arrow keys and a swipe move too.
	  The next photo loads only when the person moves to it.
	- No photo, the provider off, no key or a cap: the card shows nothing. No error shows.
-->
<script lang="ts">
	import { keyStep } from '../listing/photoRoll';
	import { askPhoto, loadPhotos, openPhotos } from './api';
	import { hasGallery, needsPoll, NO_PHOTOS, photoAt, POLL_MAX, POLL_MS, readView, shown, step, type PhotoView } from './photos';

	interface Props {
		placeId: number;
	}
	let { placeId }: Props = $props();

	/** A swipe moves the photo when the finger moves this many pixels sideways. */
	const SWIPE_PX = 40;

	let view = $state<PhotoView>(NO_PHOTOS);
	let pos = $state(0);
	let polls = 0;
	let timer: ReturnType<typeof setTimeout> | null = null;
	let ctrl: AbortController | null = null;
	let touchX: number | null = null;
	let touchY = 0;

	let current = $derived(photoAt(view, pos));
	let total = $derived(shown(view).length);

	function quiet() {
		// A failed request gives no photo. The card shows no error.
	}

	function schedule() {
		if (timer) clearTimeout(timer);
		timer = null;
		const c = ctrl;
		if (!c || c.signal.aborted || polls >= POLL_MAX || !needsPoll(view, photoAt(view, pos))) return;
		polls += 1;
		timer = setTimeout(() => {
			loadPhotos(placeId, c.signal).then(apply).catch(quiet);
		}, POLL_MS);
	}

	function apply(raw: unknown) {
		if (ctrl?.signal.aborted) return;
		view = readView(raw, placeId);
		schedule();
	}

	$effect(() => {
		const id = placeId;
		const c = new AbortController();
		ctrl = c;
		view = NO_PHOTOS;
		pos = 0;
		polls = 0;
		openPhotos(id, c.signal).then(apply).catch(quiet);
		return () => {
			c.abort();
			if (timer) clearTimeout(timer);
			timer = null;
		};
	});

	function move(delta: number) {
		if (total < 2) return;
		pos = step(view, pos, delta);
		const p = photoAt(view, pos);
		polls = 0;
		if (p?.state === 'idle') askPhoto(placeId, p.index, ctrl?.signal).then(apply).catch(quiet);
		else schedule();
	}

	function onkey(e: KeyboardEvent) {
		const d = keyStep(e.key);
		if (!d) return;
		e.preventDefault();
		move(d);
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
		if (Math.abs(dx) >= SWIPE_PX && Math.abs(dx) > Math.abs(dy)) move(dx < 0 ? 1 : -1);
	}
</script>

{#if hasGallery(view)}
	<section class="photos" data-testid="place-photos">
		<!-- svelte-ignore a11y_no_noninteractive_tabindex, a11y_no_noninteractive_element_interactions -->
		<div
			class="viewer"
			role="group"
			aria-roledescription="carousel"
			aria-label={`Photo ${pos + 1} of ${Math.max(total, 1)}`}
			tabindex="0"
			onkeydown={onkey}
			{ontouchstart}
			{ontouchend}
		>
			{#if current?.state === 'ready' && current.src}
				<img class="photo" src={current.src} alt={`Place photo ${pos + 1}`} referrerpolicy="no-referrer" data-testid="place-photo" />
			{:else}
				<div class="photo wait" aria-busy="true" data-testid="place-photo-wait"></div>
			{/if}
			{#if total > 1}
				<button type="button" class="arrow prev" aria-label="Previous photo" title="Previous photo" onclick={() => move(-1)}>‹</button>
				<button type="button" class="arrow next" aria-label="Next photo" title="Next photo" onclick={() => move(1)}>›</button>
				<span class="pos" data-testid="place-photo-pos">{pos + 1} / {total}</span>
			{/if}
		</div>
		<p class="credit" data-testid="place-photo-credit">
			{#if current?.authors.length}
				Photo:
				{#each current.authors as a, i (i)}
					{#if i},{/if}
					{#if a.href}
						<!-- An outside link that opens only on a tap. resolve() is for app routes only. -->
						<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
						<a href={a.href} target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">{a.name}</a>
					{:else}
						{a.name}
					{/if}
				{/each}
				·
			{/if}
			<span class="google" data-testid="google-attribution">{view.attribution ?? 'Google Maps'}</span>
		</p>
	</section>
{/if}

<style>
	.photos {
		margin: 10px 0;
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
	.photo {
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
	.credit {
		margin: 4px 0 0;
		font-size: 0.8rem;
		color: var(--text-2);
	}
	.google {
		font-weight: 500;
	}
</style>
