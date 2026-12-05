<!--
	"Drive with me" (MOB-01, proposal-data-first.md section 10.5). A passenger operates the phone.
	- Owner, 2026-11-19: the "Locate me" button of the map starts, pauses and stops Drive (lib/map/locate.ts,
	  ./driving.svelte.ts). This overlay has no Stop button, no status row and no compass.
	- The mode starts watchPosition and a screen wake lock. Stop ends both.
	- Start-up: "Finding your location…", then the location dot on the map, then the side cards.
	- Owner, 2026-11-18: the map turns with the direction of travel (heading-up) and shows the car low in the middle
	  of the map. The map shows a location marker.
	- Paused (a map move of the person): the side cards and the side tags hide, the camera stays, the marker moves.
	  A pause of 1 hour or more stops Drive (./driving.svelte.ts).
	- Owner, 2026-11-18: floating listing cards at each side. The left stack shows the listings on the left side of the
	  road within about two blocks, the right stack the ones on the right side (./sides.ts). Each stack shows 4 cards.
	  A swipe or a scroll shows the others ("+N more"). From 700 px the stacks float in the left and right quarters.
	  Narrower: two half-width stacks under the map.
	- The listings come from the loaded GeoJSON with the map filters. The mode loads the "new" and "price change"
	  marks one time at the start (GET /api/drive/marks). The thumbnails of the cards load one time for each
	  listing (GET /api/listings/cards). The mode sends no request for each position.
	- Owner, 2026-11-18: the mode has no voice.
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
	import { cardOf, distanceText, NO_MARKS, shortFacts, type DriveCard, type DriveMarks } from './nearest';
	import {
		columnIds,
		HeadingTracker,
		NO_COLUMNS,
		NO_HITS,
		pickSides,
		relateAll,
		SIDE_VISIBLE,
		stabilize,
		type Columns,
		type Course,
		type Place,
		type Side,
		type SideHit,
		type Slot
	} from './sides';
	import { driveMode } from './driving.svelte';
	import { ScreenWake } from './wake';

	interface Props {
		listings: FeatureCollection;
		/** The car, the heading, the map bearing and the side listings for the map. Null at the start and at the end. */
		ondrive: (view: DriveView | null) => void;
		onselect: (id: number) => void;
		/** True while Drive is paused. The side cards hide and the camera does not follow. */
		paused?: boolean;
		/** True while a panel is open. The side cards then hide, so the panel has room. */
		compact?: boolean;
		/** The height of the drive part at the bottom in CSS pixels. The map page puts the open panel above it. */
		height?: number;
	}

	let { listings, ondrive, onselect, paused = false, compact = false, height = $bindable(0) }: Props = $props();

	const SIDES: Side[] = ['left', 'right'];

	let pos = $state<[number, number] | null>(null);
	/** The number of GPS fixes. The browser tests wait on it. */
	let fixes = $state(0);
	let accuracy = $state<number | null>(null);
	let course = $state<Course>({ heading: null, moving: false, speed: null });
	let geoError = $state('');
	let marks = $state<DriveMarks>(NO_MARKS);
	let cols = $state<Columns<Slot>>(NO_COLUMNS);
	let thumbs = $state<Record<number, string | null>>({});
	let winW = $state(1280);
	let rootH = $state(0);
	let stacks = $state<Record<Side, HTMLElement | undefined>>({ left: undefined, right: undefined });
	/** The cards under the visible part of each stack ("+N more"). */
	let below = $state<Record<Side, number>>({ left: 0, right: 0 });
	let wide = $derived(driveWide(winW));
	const today = new Date().toISOString().slice(0, 10);
	/** The side of a listing needs a direction. Before the first heading the map is north-up, so north is ahead. */
	let sideHeading = $derived(course.heading ?? 0);
	let hits = $derived<ReadonlyMap<number, SideHit>>(pos ? relateAll(listings, pos, sideHeading) : NO_HITS);
	let columns = $derived({ left: columnCards(cols.left), right: columnCards(cols.right) });
	let bearing = $derived(course.heading ?? 0);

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

	/** The time of the last swipe or scroll of a person on each stack. A plain object: the view does not depend on it. */
	const touched: Record<Side, number> = { left: 0, right: 0 };
	/** After a swipe the stack stays where the person left it for this time (ms). Then the nearest cards show again. */
	const HOLD_MS = 8000;

	/** Record each swipe, wheel turn and press of a person on a stack. */
	function holdOn(el: HTMLElement, side: Side) {
		const mark = () => (touched[side] = Date.now());
		const kinds = ['wheel', 'touchstart', 'pointerdown'] as const;
		for (const k of kinds) el.addEventListener(k, mark, { passive: true });
		return {
			destroy() {
				for (const k of kinds) el.removeEventListener(k, mark);
			}
		};
	}
	/** The ids with a card request sent. A plain object: the view does not depend on it. */
	const asked: Record<number, true> = {};
	const tracker = new HeadingTracker();
	const screen = new ScreenWake(() => {});
	let watchId: number | null = null;
	const ctrl = new AbortController();

	function onPosition(p: GeolocationPosition) {
		if (driveMode.expire()) return;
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
		// One stack update for each fix. The hysteresis counts the updates (./sides.ts).
		cols = stabilize(cols, columnIds(pickSides(hits.values())));
	}

	function onGeoError(e: GeolocationPositionError) {
		if (e.code === e.PERMISSION_DENIED) geoError = 'Location access is off';
		else if (!pos) geoError = 'No location yet';
	}

	/** The cards under the visible part of a stack. */
	function countBelow(el: HTMLElement | undefined, n: number): number {
		if (!el || n <= SIDE_VISIBLE) return 0;
		const step = el.scrollHeight / n;
		return Math.max(0, Math.round((el.scrollHeight - el.scrollTop - el.clientHeight) / step));
	}

	function measure(side: Side) {
		below[side] = countBelow(stacks[side], columns[side].length);
	}

	// The map: the car, the marker heading (a dot only while stopped), the bearing and the side tags.
	$effect(() => {
		const p = pos;
		if (!p) return;
		const follow = !paused;
		const sides: DriveView['sides'] = [];
		if (follow)
			for (const side of SIDES)
				for (const s of cols[side]) {
					const h = hits.get(s.id);
					const c = h ? (listings.features[h.index]?.geometry?.coordinates as [number, number] | undefined) : undefined;
					if (c) sides.push({ id: s.id, lon: c[0], lat: c[1], side });
				}
		const view: DriveView = { pos: p, accuracy, heading: course.moving ? course.heading : null, bearing, sides, follow };
		untrack(() => ondrive(view));
	});

	// Each update: the stack goes back to the nearest cards, unless a person moved it a short time ago.
	// A snap container keeps its snapped card in place when the cards change order. So set the top again.
	// "+N more" follows the card count of each stack.
	$effect(() => {
		void columns.left;
		void columns.right;
		void stacks.left;
		void stacks.right;
		untrack(() =>
			SIDES.forEach((side) => {
				const el = stacks[side];
				if (el && Date.now() - touched[side] > HOLD_MS) el.scrollTop = 0;
				measure(side);
			})
		);
	});

	// The thumbnails of the cards. One request for each new listing, never one for each position.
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

	// The map page keeps an open panel above the drive part at the bottom. A wide screen has no drive part there.
	$effect(() => {
		const next = wide ? 0 : rootH;
		if (height !== next) height = next;
	});

	onMount(() => {
		ondrive(null);
		if (!('geolocation' in navigator)) {
			geoError = 'This browser gives no location.';
		} else {
			watchId = navigator.geolocation.watchPosition(onPosition, onGeoError, {
				enableHighAccuracy: true,
				maximumAge: 2000,
				timeout: 20000
			});
		}
		void screen.acquire();
		// A paused Drive stops after 1 hour, also with no new GPS fix. A phone can stop the timers of a hidden page.
		const expire = () => driveMode.expire();
		const timer = setInterval(expire, 60_000);
		document.addEventListener('visibilitychange', expire);
		ctrl.signal.addEventListener('abort', () => {
			clearInterval(timer);
			document.removeEventListener('visibilitychange', expire);
		});
		api<{ new: number[]; price_change: number[] }>('/api/drive/marks', { signal: ctrl.signal })
			.then((r) => (marks = { new: new Set(r.new), priceChange: new Set(r.price_change) }))
			.catch(() => {
				// The cards then show no "new" or "price change" mark.
			});
	});

	onDestroy(() => {
		ctrl.abort();
		if (watchId !== null) navigator.geolocation.clearWatch(watchId);
		void screen.release();
		ondrive(null);
	});
</script>

<svelte:window bind:innerWidth={winW} />

<div class="drive" class:wide data-testid="drive-mode" data-layout={wide ? 'columns' : 'strips'} data-fixes={fixes} bind:offsetHeight={rootH}>
	{#if !pos || geoError}
		<p class="finding" class:error={!!geoError} role={geoError ? 'alert' : 'status'} data-testid="drive-finding">
			{#if geoError}{geoError}{:else}<span class="pulse" aria-hidden="true"></span>Finding your location…{/if}
		</p>
	{/if}
	{#if pos && !compact && !paused}
		<div class="sides">
			{#each SIDES as side (side)}
				<section class="side {side}" style:--side={SIDE_COLOR[side]} data-testid={`drive-${side}`} aria-label={side === 'left' ? 'Listings on the left' : 'Listings on the right'}>
					{#if columns[side].length}
						<div class="stackwrap">
							<div class="stack" bind:this={stacks[side]} onscroll={() => measure(side)} use:holdOn={side} data-testid={`drive-stack-${side}`}>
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
											<span class="facts">{wide ? factsText(c) : shortFacts(c)}</span>
											<span class="addr">{c.address}</span>
											<span class="dist">{distanceText(c.distanceM)} · {c.place}</span>
										</span>
									</button>
								{/each}
							</div>
							{#if below[side] > 0}<span class="more" data-testid={`drive-more-${side}`}>+{below[side]} more</span>{/if}
						</div>
					{:else}
						<p class="none">No listings on this side</p>
					{/if}
				</section>
			{/each}
		</div>
	{/if}
</div>

<style>
	/* Phone: the drive part floats at the bottom: the two half-width stacks. */
	.drive {
		--card-h: 72px;
		--gap: 6px;
		position: absolute;
		z-index: 20;
		left: 8px;
		right: 8px;
		bottom: calc(8px + var(--safe-bottom));
		display: flex;
		flex-direction: column;
		gap: var(--gap);
		max-width: 720px;
		margin: 0 auto;
		pointer-events: none;
	}
	.drive > * {
		pointer-events: auto;
	}
	.finding {
		position: fixed;
		z-index: 21;
		top: calc(76px + var(--safe-top));
		left: 50%;
		transform: translateX(-50%);
		display: flex;
		align-items: center;
		gap: 8px;
		max-width: min(420px, calc(100vw - 32px));
		margin: 0;
		padding: 10px 16px;
		border-radius: 999px;
		background: var(--surface);
		box-shadow: var(--shadow);
		font-weight: 600;
	}
	.finding.error {
		border-radius: 14px;
		color: var(--danger);
	}
	.pulse {
		flex: none;
		width: 12px;
		height: 12px;
		border-radius: 50%;
		background: #1a73e8;
		animation: pulse 1.2s ease-in-out infinite;
	}
	@keyframes pulse {
		50% {
			opacity: 0.3;
			transform: scale(0.7);
		}
	}
	@media (prefers-reduced-motion: reduce) {
		.pulse {
			animation: none;
		}
	}
	/* The stacks are not a panel. Each card floats over the map. */
	.sides {
		display: grid;
		grid-template-columns: 1fr 1fr;
		gap: var(--gap);
		height: calc(4 * var(--card-h) + 3 * var(--gap) + 8px);
		align-items: end;
		pointer-events: none;
	}
	.side {
		display: flex;
		flex-direction: column;
		justify-content: flex-end;
		min-width: 0;
		max-height: 100%;
		pointer-events: none;
	}
	.stackwrap {
		position: relative;
		min-height: 0;
		max-height: 100%;
		display: flex;
		flex-direction: column;
	}
	.stack {
		display: flex;
		flex-direction: column;
		min-height: 0;
		gap: var(--gap);
		max-height: calc(4 * var(--card-h) + 3 * var(--gap) + 8px);
		padding: 4px;
		margin: -4px;
		overflow-y: auto;
		overscroll-behavior: contain;
		scroll-snap-type: y mandatory;
		scroll-padding: 4px;
		scrollbar-width: none;
		pointer-events: auto;
	}
	.stack::-webkit-scrollbar {
		display: none;
	}
	.more {
		position: absolute;
		left: 50%;
		bottom: -6px;
		transform: translateX(-50%);
		padding: 1px 8px;
		border-radius: 999px;
		background: var(--side);
		color: #fff;
		font-size: 0.7rem;
		font-weight: 700;
		white-space: nowrap;
		box-shadow: var(--shadow);
		pointer-events: none;
	}
	.card {
		flex: none;
		margin: 0;
		height: var(--card-h);
		display: grid;
		grid-template-columns: 40px minmax(0, 1fr);
		gap: 6px;
		align-items: start;
		text-align: left;
		padding: 4px 6px;
		min-width: 0;
		border: none;
		border-left: 4px solid var(--side);
		border-radius: 14px;
		background: var(--surface);
		box-shadow: var(--shadow);
		scroll-snap-align: start;
		overflow: hidden;
	}
	.thumb {
		position: relative;
		width: 40px;
		height: 40px;
		border-radius: 8px;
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
		min-width: 0;
		line-height: 1.25;
	}
	.top {
		display: flex;
		align-items: center;
		gap: 4px;
		min-width: 0;
		overflow: hidden;
	}
	.price {
		font-weight: 700;
		font-size: 0.9rem;
		white-space: nowrap;
	}
	.mark {
		font-size: 0.62rem;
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
		font-size: 0.72rem;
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
		align-self: flex-start;
		margin: 0;
		padding: 6px 10px;
		font-size: 0.75rem;
		border-radius: 999px;
		background: var(--surface);
		box-shadow: var(--shadow);
		color: var(--text-2);
		pointer-events: auto;
	}
	.side.right .none {
		align-self: flex-end;
	}

	/* From 700 px: the stacks float in the left and right quarters. */
	.drive.wide {
		--card-h: 108px;
		--gap: 8px;
		inset: 0;
		max-width: none;
		margin: 0;
	}
	.wide .sides {
		display: contents;
	}
	.wide .side {
		position: absolute;
		top: calc(68px + var(--safe-top));
		bottom: calc(8px + var(--safe-bottom));
		width: calc(25% - 16px);
		justify-content: flex-start;
	}
	.wide .side.left {
		left: 8px;
	}
	.wide .side.right {
		right: 8px;
	}
	.wide .card {
		grid-template-columns: minmax(64px, 36%) minmax(0, 1fr);
		gap: 8px;
		padding: 6px 8px 6px 6px;
	}
	.wide .thumb {
		width: 100%;
		height: calc(var(--card-h) - 12px);
	}
	.wide .price {
		font-size: 1.05rem;
	}
	.wide .facts,
	.wide .addr,
	.wide .dist {
		font-size: 0.8rem;
	}
	.wide .mark {
		font-size: 0.68rem;
	}
</style>
