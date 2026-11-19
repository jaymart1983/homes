<!--
	"Drive with me" (MOB-01, proposal-data-first.md section 10.5). A passenger operates the phone.
	- The mode starts watchPosition and a screen wake lock. Stop ends both.
	- Owner, 2026-11-18: the map turns with the direction of travel (heading-up) and shows the car low in the middle
	  of the map. The compass button changes between heading-up and north-up. The map shows a location marker.
	- Owner, 2026-11-18: two side columns. The left column shows up to 4 listings on the left side of the road within
	  about one block, the right column the ones on the right side (./sides.ts). From 700 px the columns are at the
	  left and right quarters. Narrower: two strips under the map (left half, right half).
	- The listings come from the loaded GeoJSON with the map filters. The mode loads the "new" and "price change"
	  marks one time at the start (GET /api/drive/marks). The thumbnails of the column cards load one time for each
	  listing (GET /api/listings/cards). The mode sends no request for each position.
	- An option speaks a short alert for a new listing that comes near, with its side of the road.
-->
<script lang="ts">
	import { onDestroy, onMount, untrack } from 'svelte';
	import { api } from '../api';
	import { price } from '../format';
	import { factsText, loadCards } from '../listing/cards';
	import RatingBadge from '../listing/RatingBadge.svelte';
	import type { FeatureCollection } from '../map/layers';
	import { driveWide, type DriveView } from './layout';
	import { SIDE_COLOR } from './mapDrive';
	import { cardOf, distanceText, nearest, NO_MARKS, spokenText, toAnnounce, withSides, type DriveCard, type DriveMarks } from './nearest';
	import { columnIds, HeadingTracker, NO_COLUMNS, NO_HITS, pickSides, relateAll, stabilize, type Columns, type Course, type Place, type Side, type SideHit, type Slot } from './sides';
	import { ScreenWake, type WakeState } from './wake';

	interface Props {
		listings: FeatureCollection;
		/** The car, the heading, the map bearing and the side listings for the map. Null at the start and at the end. */
		ondrive: (view: DriveView | null) => void;
		onselect: (id: number) => void;
		onstop: () => void;
		/** True while a panel is open. The mode then shows the status row only, so the panel has room. */
		compact?: boolean;
		/** The height of the drive part at the bottom in CSS pixels. The map page puts the open panel above it. */
		height?: number;
	}

	let { listings, ondrive, onselect, onstop, compact = false, height = $bindable(0) }: Props = $props();

	const VOICE_KEY = 'scout.drive.voice';
	const NORTH_KEY = 'scout.drive.north';
	const SIDES: Side[] = ['left', 'right'];

	let pos = $state<[number, number] | null>(null);
	/** The number of GPS fixes. The browser tests wait on it. */
	let fixes = $state(0);
	let accuracy = $state<number | null>(null);
	let course = $state<Course>({ heading: null, moving: false, speed: null });
	let geoError = $state('');
	let wake = $state<WakeState>('off');
	let marks = $state<DriveMarks>(NO_MARKS);
	let voice = $state(readFlag(VOICE_KEY));
	let headingUp = $state(!readFlag(NORTH_KEY));
	let cols = $state<Columns<Slot>>(NO_COLUMNS);
	let thumbs = $state<Record<number, string | null>>({});
	let winW = $state(1280);
	let rootH = $state(0);
	let statusH = $state(0);
	let wide = $derived(driveWide(winW));
	const today = new Date().toISOString().slice(0, 10);
	/** The side of a listing needs a direction. Before the first heading the map is north-up, so north is ahead. */
	let sideHeading = $derived(course.heading ?? 0);
	let hits = $derived<ReadonlyMap<number, SideHit>>(pos ? relateAll(listings, pos, sideHeading) : NO_HITS);
	// The nearest listings for the voice alerts (./nearest.ts), with their side of the road.
	let cards = $derived<DriveCard[]>(pos ? withSides(nearest(listings, pos, marks, today), pos, sideHeading) : []);
	let columns = $derived({ left: columnCards(cols.left), right: columnCards(cols.right) });
	let bearing = $derived(headingUp ? (course.heading ?? 0) : 0);

	type SideCard = DriveCard & { place: Place };

	function columnCards(slots: Slot[]): SideCard[] {
		const out: SideCard[] = [];
		for (const s of slots) {
			const h = hits.get(s.id);
			const f = h ? listings.features[h.index] : undefined;
			if (h && f) out.push({ ...cardOf(f, h.id, h.distanceM, marks, today), side: h.side, place: h.place });
		}
		return out;
	}

	// The set is not state. No view reads it. It records the spoken listings only.
	// eslint-disable-next-line svelte/prefer-svelte-reactivity
	const announced = new Set<number>();
	/** The ids with a card request sent. A plain object: the view does not depend on it. */
	const asked: Record<number, true> = {};
	const tracker = new HeadingTracker();
	const screen = new ScreenWake((s) => (wake = s));
	let watchId: number | null = null;
	const ctrl = new AbortController();

	function readFlag(key: string): boolean {
		try {
			return localStorage.getItem(key) === '1';
		} catch {
			return false;
		}
	}

	function writeFlag(key: string, on: boolean) {
		try {
			localStorage.setItem(key, on ? '1' : '0');
		} catch {
			// The choice then lasts for this drive only.
		}
	}

	function setVoice(on: boolean) {
		voice = on;
		writeFlag(VOICE_KEY, on);
		if (!on && 'speechSynthesis' in window) speechSynthesis.cancel();
	}

	function toggleHeadingUp() {
		headingUp = !headingUp;
		writeFlag(NORTH_KEY, !headingUp);
	}

	function onPosition(p: GeolocationPosition) {
		geoError = '';
		const here: [number, number] = [p.coords.longitude, p.coords.latitude];
		accuracy = Number.isFinite(p.coords.accuracy) ? p.coords.accuracy : null;
		course = tracker.push({
			lon: here[0],
			lat: here[1],
			t: p.timestamp || Date.now(),
			speed: p.coords.speed,
			heading: p.coords.heading,
			accuracy
		});
		pos = here;
		fixes++;
		// One column update for each fix. The hysteresis counts the updates (./sides.ts).
		cols = stabilize(cols, columnIds(pickSides(hits.values())));
	}

	function onGeoError(e: GeolocationPositionError) {
		geoError =
			e.code === e.PERMISSION_DENIED
				? 'The position is blocked. Allow the location for Scout in the phone settings.'
				: 'The phone has no position now. The mode tries again.';
	}

	// The map: the car, the marker heading (a dot only while stopped), the bearing and the side tags.
	$effect(() => {
		const p = pos;
		if (!p) return;
		const sides: DriveView['sides'] = [];
		for (const side of SIDES)
			for (const s of cols[side]) {
				const h = hits.get(s.id);
				const c = h ? (listings.features[h.index]?.geometry?.coordinates as [number, number] | undefined) : undefined;
				if (c) sides.push({ id: s.id, lon: c[0], lat: c[1], side });
			}
		const view: DriveView = { pos: p, accuracy, heading: course.moving ? course.heading : null, bearing, sides };
		untrack(() => ondrive(view));
	});

	// The thumbnails of the column cards. One request for each new listing, never one for each position.
	$effect(() => {
		const ids = [...columns.left, ...columns.right].map((c) => c.id).filter((id) => !asked[id]);
		if (!ids.length) return;
		for (const id of ids) asked[id] = true;
		loadCards(ids)
			.then((list) => {
				const next = { ...untrack(() => thumbs) };
				for (const id of ids) next[id] = list.find((c) => c.id === id)?.thumb ?? null;
				thumbs = next;
			})
			.catch(() => {
				// The cards then show no photo.
			});
	});

	// The map page keeps an open panel above the drive part at the bottom.
	$effect(() => {
		const next = wide ? statusH : rootH;
		if (height !== next) height = next;
	});

	// Speak a new listing that comes near. The voice option is off by default.
	$effect(() => {
		const fresh = toAnnounce(cards, announced);
		if (!voice || !fresh.length || !('speechSynthesis' in window)) return;
		for (const c of fresh) speechSynthesis.speak(new SpeechSynthesisUtterance(spokenText(c)));
	});

	onMount(() => {
		ondrive(null);
		if (!('geolocation' in navigator)) {
			geoError = 'This browser gives no position.';
		} else {
			watchId = navigator.geolocation.watchPosition(onPosition, onGeoError, {
				enableHighAccuracy: true,
				maximumAge: 2000,
				timeout: 20000
			});
		}
		void screen.acquire();
		api<{ new: number[]; price_change: number[] }>('/api/drive/marks', { signal: ctrl.signal })
			.then((r) => {
				marks = { new: new Set(r.new), priceChange: new Set(r.price_change) };
				// Listings that are near at the start are not news. Only a new listing that comes near is spoken.
				for (const c of cards) if (marks.new.has(c.id)) announced.add(c.id);
			})
			.catch(() => {
				// The cards then show no "new" or "price change" mark.
			});
	});

	onDestroy(() => {
		ctrl.abort();
		if (watchId !== null) navigator.geolocation.clearWatch(watchId);
		void screen.release();
		if ('speechSynthesis' in window) speechSynthesis.cancel();
		ondrive(null);
	});
</script>

<svelte:window bind:innerWidth={winW} />

<div class="drive" class:wide data-testid="drive-mode" data-layout={wide ? 'columns' : 'strips'} data-fixes={fixes} bind:offsetHeight={rootH}>
	<div class="status" bind:offsetHeight={statusH}>
		<strong>Drive with me</strong>
		<span class="muted small" data-testid="drive-status">
			{#if geoError}{geoError}{:else if !pos}Finding the position…{:else}Position ±{Math.round(accuracy ?? 0)} m{/if}
			· Screen {wake === 'on' ? 'stays on' : wake === 'unsupported' ? 'can turn off (no wake lock)' : wake === 'refused' ? 'can turn off' : 'off'}
		</span>
		<button
			class="compass"
			class:on={headingUp}
			aria-pressed={headingUp}
			aria-label={headingUp ? 'Heading up' : 'North up'}
			title={headingUp ? 'Heading up. Tap for north up.' : 'North up. Tap for heading up.'}
			onclick={toggleHeadingUp}
			data-testid="drive-compass"
		>
			<svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true" style:transform={`rotate(${-bearing}deg)`}>
				<path d="M12 2l4 10h-8z" fill="#d93025" />
				<path d="M12 22l-4-10h8z" fill="currentColor" opacity="0.55" />
			</svg>
			<span class="nlabel">{headingUp ? 'Up' : 'N'}</span>
		</button>
		<label class="voice"><input type="checkbox" checked={voice} onchange={(e) => setVoice(e.currentTarget.checked)} /> Voice</label>
		<button class="stop" onclick={onstop} data-testid="drive-stop">Stop</button>
	</div>
	{#if !compact}
		<div class="cols">
			{#each SIDES as side (side)}
				<section class="col {side}" style:--side={SIDE_COLOR[side]} data-testid={`drive-${side}`} aria-label={side === 'left' ? 'Listings on the left' : 'Listings on the right'}>
					<h2 class="head">{side === 'left' ? '◀ Left' : 'Right ▶'}</h2>
					{#each columns[side] as c (c.id)}
						<button class="card" onclick={() => onselect(c.id)} data-testid="drive-card" data-id={c.id} data-side={side}>
							<span class="thumb">
								{#if thumbs[c.id]}<img src={thumbs[c.id]} alt="" loading="lazy" />{/if}
								<RatingBadge listingId={c.id} />
							</span>
							<span class="body">
								<span class="top">
									<span class="price">{price(c.price)}</span>
									{#if c.mark === 'new'}<span class="mark new">New</span>{:else if c.mark === 'price_change'}<span class="mark change">Price change</span>{/if}
								</span>
								<span class="facts">{factsText(c)}</span>
								<span class="addr">{c.address}</span>
								<span class="dist">{distanceText(c.distanceM)} · {c.place}</span>
							</span>
						</button>
					{:else}
						<p class="none muted">No listings on this side</p>
					{/each}
				</section>
			{/each}
		</div>
	{/if}
</div>

<style>
	/* Phone: one dock at the bottom. The status row, then the two strips side by side. */
	.drive {
		position: absolute;
		z-index: 20;
		left: 8px;
		right: 8px;
		bottom: calc(8px + var(--safe-bottom));
		display: flex;
		flex-direction: column;
		gap: 6px;
		background: var(--surface);
		border-radius: var(--radius);
		box-shadow: var(--shadow);
		padding: 8px;
		max-width: 720px;
		margin: 0 auto;
	}
	.status {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 4px 10px;
	}
	.status .small {
		flex: 1 1 140px;
		font-size: 0.8rem;
	}
	.voice {
		display: flex;
		align-items: center;
		gap: 6px;
		min-height: var(--touch);
		margin: 0;
		color: var(--text);
	}
	.voice input {
		width: 20px;
		height: 20px;
		min-height: 20px;
	}
	.compass {
		display: inline-flex;
		align-items: center;
		gap: 4px;
		min-width: var(--touch);
		padding: 0 8px;
	}
	.compass svg {
		transition: transform 0.9s linear;
	}
	.compass.on {
		border-color: var(--accent);
	}
	.nlabel {
		font-size: 0.75rem;
		font-weight: 700;
	}
	.stop {
		min-width: 72px;
		background: var(--danger);
		color: #fff;
		border-color: var(--danger);
		font-weight: 600;
	}
	.cols {
		display: grid;
		grid-template-columns: 1fr 1fr;
		gap: 6px;
		max-height: 44vh;
		overflow-y: auto;
		overscroll-behavior: contain;
	}
	.col {
		display: flex;
		flex-direction: column;
		gap: 6px;
		min-width: 0;
	}
	.head {
		margin: 0;
		font-size: 0.75rem;
		font-weight: 700;
		color: var(--side);
		text-transform: uppercase;
		letter-spacing: 0.04em;
	}
	.col.right .head {
		text-align: right;
	}
	.card {
		display: grid;
		grid-template-columns: 52px minmax(0, 1fr);
		gap: 6px;
		align-items: start;
		text-align: left;
		padding: 6px;
		min-width: 0;
		border-left: 4px solid var(--side);
	}
	.thumb {
		position: relative;
		width: 52px;
		height: 52px;
		border-radius: 6px;
		overflow: hidden;
		background: var(--surface-2);
	}
	.thumb img {
		width: 100%;
		height: 100%;
		object-fit: cover;
		display: block;
	}
	/* The rating badge is small on a small thumbnail. */
	.thumb :global(.rbadge) {
		top: 2px;
		left: 2px;
		padding: 0 3px;
		font-size: 0.7rem;
	}
	.body {
		display: flex;
		flex-direction: column;
		gap: 1px;
		min-width: 0;
	}
	.top {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 2px 4px;
	}
	.price {
		font-weight: 700;
		font-size: 0.95rem;
	}
	.mark {
		font-size: 0.65rem;
		font-weight: 700;
		border-radius: 999px;
		padding: 1px 5px;
		white-space: nowrap;
	}
	.mark.new {
		background: var(--accent);
		color: var(--accent-text);
	}
	.mark.change {
		background: var(--warn-bg);
		color: var(--warn-text);
	}
	.facts,
	.addr,
	.dist {
		font-size: 0.75rem;
		max-width: 100%;
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}
	.addr {
		color: var(--text-2);
	}
	.dist {
		font-weight: 600;
	}
	.none {
		margin: 0;
		font-size: 0.8rem;
		padding: 8px 4px;
	}
	/* A phone strip is narrow: a smaller photo, and the facts and the distance can take two lines. */
	.drive:not(.wide) .card {
		grid-template-columns: 40px minmax(0, 1fr);
	}
	.drive:not(.wide) .thumb {
		width: 40px;
		height: 40px;
	}
	.drive:not(.wide) .facts,
	.drive:not(.wide) .dist {
		white-space: normal;
	}

	/* From 700 px: the columns at the left and right quarters, the status row under the middle half. */
	.drive.wide {
		inset: 0;
		max-width: none;
		margin: 0;
		padding: 0;
		background: none;
		box-shadow: none;
		border-radius: 0;
		pointer-events: none;
	}
	.wide .status {
		position: absolute;
		left: calc(25% + 8px);
		right: calc(25% + 8px);
		bottom: calc(8px + var(--safe-bottom));
		padding: 8px;
		background: var(--surface);
		border-radius: var(--radius);
		box-shadow: var(--shadow);
		pointer-events: auto;
	}
	.wide .cols {
		display: contents;
	}
	.wide .col {
		position: absolute;
		top: calc(64px + var(--safe-top));
		bottom: calc(8px + var(--safe-bottom));
		width: calc(25% - 12px);
		padding: 8px;
		overflow-y: auto;
		overscroll-behavior: contain;
		background: var(--surface);
		border-radius: var(--radius);
		box-shadow: var(--shadow);
		pointer-events: auto;
	}
	.wide .col.left {
		left: 8px;
	}
	.wide .col.right {
		right: 8px;
	}
	.wide .card {
		grid-template-columns: minmax(64px, 38%) minmax(0, 1fr);
	}
	.wide .thumb {
		width: 100%;
		height: auto;
		aspect-ratio: 4 / 3;
	}
	.wide .price {
		font-size: 1.05rem;
	}
	.wide .facts,
	.wide .addr,
	.wide .dist {
		font-size: 0.8rem;
	}
</style>
