<!--
	"Drive with me" (MOB-01, proposal-data-first.md section 10.5). A passenger operates the phone.
	- The mode starts watchPosition and a screen wake lock. Stop ends both.
	- The map follows the position at street zoom.
	- The 4 nearest listings that pass the map filters show as cards. The browser finds them in the loaded GeoJSON.
	- The mode loads the "new" and "price change" marks one time at the start (GET /api/drive/marks).
	  It sends no request for each position. It starts no photo fetch and no data-source request.
	- An option speaks a short alert for a new listing that comes near.
-->
<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import { api } from '../api';
	import { count, price } from '../format';
	import type { FeatureCollection } from '../map/layers';
	import { distanceM, distanceText, nearest, NO_MARKS, spokenText, toAnnounce, type DriveCard, type DriveMarks } from './nearest';
	import { ScreenWake, type WakeState } from './wake';

	interface Props {
		listings: FeatureCollection;
		/** Move the map to the position at street zoom. */
		oncamera: (center: [number, number]) => void;
		onselect: (id: number) => void;
		onstop: () => void;
		/** True while a panel is open. The mode then shows the status row only, so the panel has room. */
		compact?: boolean;
		/** The height of the overlay in CSS pixels. The map page puts the open panel above it. */
		height?: number;
	}

	let { listings, oncamera, onselect, onstop, compact = false, height = $bindable(0) }: Props = $props();

	const FOLLOW_ZOOM_MS = 2500;
	const FOLLOW_MOVE_M = 25;
	const VOICE_KEY = 'scout.drive.voice';

	let pos = $state<[number, number] | null>(null);
	let accuracy = $state<number | null>(null);
	let geoError = $state('');
	let wake = $state<WakeState>('off');
	let marks = $state<DriveMarks>(NO_MARKS);
	let voice = $state(readVoice());
	const today = new Date().toISOString().slice(0, 10);
	let cards = $derived<DriveCard[]>(pos ? nearest(listings, pos, marks, today) : []);

	// The set is not state. No view reads it. It records the spoken listings only.
	// eslint-disable-next-line svelte/prefer-svelte-reactivity
	const announced = new Set<number>();
	const screen = new ScreenWake((s) => (wake = s));
	let watchId: number | null = null;
	let lastCamera = 0;
	let lastCenter: [number, number] | null = null;
	const ctrl = new AbortController();

	function readVoice(): boolean {
		try {
			return localStorage.getItem(VOICE_KEY) === '1';
		} catch {
			return false;
		}
	}

	function setVoice(on: boolean) {
		voice = on;
		try {
			localStorage.setItem(VOICE_KEY, on ? '1' : '0');
		} catch {
			// The choice then lasts for this drive only.
		}
		if (!on && 'speechSynthesis' in window) speechSynthesis.cancel();
	}

	function onPosition(p: GeolocationPosition) {
		geoError = '';
		const here: [number, number] = [p.coords.longitude, p.coords.latitude];
		pos = here;
		accuracy = Number.isFinite(p.coords.accuracy) ? p.coords.accuracy : null;
		const now = Date.now();
		if (!lastCenter || (now - lastCamera >= FOLLOW_ZOOM_MS && distanceM(lastCenter, here) >= FOLLOW_MOVE_M)) {
			lastCamera = now;
			lastCenter = here;
			oncamera(here);
		}
	}

	function onGeoError(e: GeolocationPositionError) {
		geoError =
			e.code === e.PERMISSION_DENIED
				? 'The position is blocked. Allow the location for Scout in the phone settings.'
				: 'The phone has no position now. The mode tries again.';
	}

	// Speak a new listing that comes near. The voice option is off by default.
	$effect(() => {
		const fresh = toAnnounce(cards, announced);
		if (!voice || !fresh.length || !('speechSynthesis' in window)) return;
		for (const c of fresh) speechSynthesis.speak(new SpeechSynthesisUtterance(spokenText(c)));
	});

	onMount(() => {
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
	});

	function facts(c: DriveCard): string {
		return [
			c.beds !== null ? `${c.beds} bd` : null,
			c.baths !== null ? `${c.baths} ba` : null,
			count(c.sqft, 'sq ft'),
			c.daysOnMarket !== null ? `${c.daysOnMarket} d` : null
		]
			.filter(Boolean)
			.join(' · ');
	}
</script>

<div class="drive" data-testid="drive-mode" bind:offsetHeight={height}>
	<div class="status">
		<strong>Drive with me</strong>
		<span class="muted small" data-testid="drive-status">
			{#if geoError}{geoError}{:else if !pos}Finding the position…{:else}Position ±{Math.round(accuracy ?? 0)} m{/if}
			· Screen {wake === 'on' ? 'stays on' : wake === 'unsupported' ? 'can turn off (no wake lock)' : wake === 'refused' ? 'can turn off' : 'off'}
		</span>
		<label class="voice"><input type="checkbox" checked={voice} onchange={(e) => setVoice(e.currentTarget.checked)} /> Voice</label>
		<button class="stop" onclick={onstop} data-testid="drive-stop">Stop</button>
	</div>
	{#if !compact}
		{#if pos && !cards.length}
			<p class="empty">No listing passes the map filters.</p>
		{/if}
		<div class="grid">
			{#each cards as c (c.id)}
				<button class="tile" onclick={() => onselect(c.id)} data-testid="drive-card" data-id={c.id}>
					<span class="top">
						<span class="price">{price(c.price)}</span>
						{#if c.mark === 'new'}<span class="mark new">New</span>{:else if c.mark === 'price_change'}<span class="mark change">Price change</span>{/if}
					</span>
					<span class="facts">{facts(c)}</span>
					<span class="addr">{c.address}</span>
					<span class="dist">{distanceText(c.distanceM)}</span>
				</button>
			{/each}
		</div>
	{/if}
</div>

<style>
	.drive {
		position: absolute;
		z-index: 20;
		left: 8px;
		right: 8px;
		bottom: 8px;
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
	.stop {
		min-width: 72px;
		background: var(--danger);
		color: #fff;
		border-color: var(--danger);
		font-weight: 600;
	}
	.grid {
		display: grid;
		grid-template-columns: 1fr 1fr;
		gap: 6px;
	}
	.tile {
		display: flex;
		flex-direction: column;
		align-items: flex-start;
		gap: 2px;
		text-align: left;
		min-height: 88px;
		padding: 8px;
		min-width: 0;
	}
	.top {
		display: flex;
		width: 100%;
		justify-content: space-between;
		gap: 4px;
	}
	.price {
		font-weight: 700;
		font-size: 1.05rem;
	}
	.mark {
		font-size: 0.7rem;
		font-weight: 700;
		border-radius: 999px;
		padding: 1px 6px;
		white-space: nowrap;
		align-self: center;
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
	.addr {
		font-size: 0.8rem;
		max-width: 100%;
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}
	.addr {
		color: var(--text-2);
	}
	.dist {
		font-size: 0.85rem;
		font-weight: 600;
	}
	.empty {
		margin: 0;
	}
</style>
