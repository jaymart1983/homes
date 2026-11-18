<!--
	The File tiles at the right edge of the map (owner, 2026-11-18). They replace the Files drawer.
	- Each File is a tile with its own color and pattern (tileLook.ts). Only the left part of a tile shows.
	- The tiles stack from top to bottom and overlap. More Files give a smaller step, so all tiles fit the height.
	- Hover or focus pulls a tile out to the left, above the other tiles. The face shows the title, the summary,
	  the addresses of its listings, the "!" review flag, the visit mark and the "⋮" menu (Archive, Delete).
	- An address shows a card with the photo on hover. A click opens the listing and centers the map on it.
	- A click on a tile opens the File window. A click on the open tile closes it.
	- The tiles of the Files that hold the selected listing slide half out (filesStore.pulled).
	- A tile whose research finished after the last open of this person pulses gently until the person opens it.
	- Phone: a strip of tile tabs at the bottom edge that scrolls sideways.
	The "+" button makes a new File. The Filter panel of the top bar shows and sorts the Files (files.svelte.ts).
	?file=<id> opens a File on load.
-->
<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import Menu from '../admin/Menu.svelte';
	import { errorText } from '../api';
	import { dismiss } from '../components/dismiss';
	import { price } from '../format';
	import type { ListingCard } from '../listing/cards';
	import { notify } from '../notify/notify.svelte';
	import { mapCommands } from '../scope/scope.svelte';
	import RichText from '../text/RichText.svelte';
	import type { Ref } from '../text/types';
	import { createFile, deleteFile, FILE_KINDS, KIND_LABEL, listFiles, MAX_TITLE, patchFile, type FileKind, type FileTile } from './api';
	import { filesStore, loadFilesFilter, shownTiles } from './files.svelte';
	import './patterns.css';
	import { stackStep, TILE_H, tileInitials, tileLook } from './tileLook';
	import { TILE_ADDRESSES, tileListings } from './tileListings';

	let error = $state('');
	let loading = $state(false);
	let creating = $state(false);
	let newTitle = $state('');
	let newKind = $state<FileKind>('house');
	let busy = $state(false);
	let listH = $state(600);
	/** The listing cards of each tile, by "<id>:<version>". */
	let cards = $state<Record<string, ListingCard[]>>({});
	/** The address card under the pointer. */
	/**
	 * The address card under the pointer (owner, 2026-11-18): x is the pointer, mid the middle of the hovered row,
	 * both in window pixels. The card shows right of the pointer, or left of it at the right edge of the window.
	 */
	let peek = $state<{ tile: number; card: ListingCard; x: number; mid: number } | null>(null);
	let cardH = $state(170);
	let winW = $state(1280);
	let winH = $state(800);
	const CARD_W = 210;
	const CARD_GAP = 14;
	let cardLeft = $derived(
		peek ? (peek.x + CARD_GAP + CARD_W <= winW - 8 ? peek.x + CARD_GAP : Math.max(8, peek.x - CARD_GAP - CARD_W)) : 0
	);
	let cardTop = $derived(peek ? Math.round(Math.min(winH - cardH - 8, Math.max(8, peek.mid - cardH / 2))) : 0);

	// The Filter panel of the top bar sets the visit filter and the order (files.svelte.ts).
	let tiles = $derived(shownTiles(filesStore.tiles, filesStore.visitShow, filesStore.visitSort));
	let step = $derived(stackStep(tiles.length, listH, TILE_H));

	async function load(): Promise<void> {
		loading = true;
		try {
			filesStore.tiles = (await listFiles()).files;
			error = '';
		} catch (err) {
			error = errorText(err);
		} finally {
			loading = false;
		}
	}

	// Load on start and on each filesStore.refresh().
	$effect(() => {
		void filesStore.version;
		void load();
	});

	onMount(() => {
		loadFilesFilter();
		filesStore.fromLocation();
		return notify.start();
	});

	function keyOf(t: FileTile): string {
		return `${t.id}:${t.version}`;
	}

	/** Load the addresses of a tile on its first hover or focus. */
	function want(t: FileTile): void {
		const key = keyOf(t);
		if (key in cards) return;
		cards = { ...cards, [key]: [] };
		void tileListings(t).then((c) => (cards = { ...cards, [key]: c }));
	}

	/** The tile of the last click. It slides back at once, so it does not cover the File window. */
	let rest = $state<number | null>(null);

	function toggle(t: FileTile): void {
		rest = t.id;
		if (filesStore.openId === t.id && filesStore.shown) filesStore.close();
		else filesStore.open(t.id);
	}

	/**
	 * Owner bug, 2026-11-18: a click on a tile opened its first listing. The tile slides out under a pointer that
	 * does not move, so the click lands on an address. An address works only after the pointer moved over it,
	 * after the slide. A click on an address that is not armed opens the File, as a click on the tile does.
	 */
	const SLIDE_MS = 350;
	let outAt = 0;
	let armed = $state<number | null>(null);

	function enter(t: FileTile): void {
		want(t);
		outAt = performance.now();
		armed = null;
	}

	function arm(t: FileTile, c: ListingCard, e: PointerEvent): void {
		if (performance.now() - outAt < SLIDE_MS) return;
		armed = c.id;
		// The card follows the pointer along the row and moves to each new row.
		showCard(t, c, e);
	}

	/**
	 * Owner, 2026-11-18: "Show more" on a pulled-out tile opens it downward in place: the executive summary, then
	 * each listing of the File. "Show less" or a pointer that stays away for COLLAPSE_MS folds it again.
	 */
	const COLLAPSE_MS = 700;
	let expanded = $state<number | null>(null);
	let collapseTimer: ReturnType<typeof setTimeout> | null = null;

	function expand(t: FileTile): void {
		want(t);
		expanded = t.id;
		stay();
	}

	function collapse(): void {
		stay();
		expanded = null;
	}

	function stay(): void {
		if (collapseTimer) clearTimeout(collapseTimer);
		collapseTimer = null;
	}

	function leaveTile(t: FileTile): void {
		peek = null;
		rest = null;
		if (expanded !== t.id) return;
		stay();
		collapseTimer = setTimeout(() => (expanded = null), COLLAPSE_MS);
	}

	/** The height of the open panel below the face: the room to the bottom of the stack, 200 to 420 px. */
	function panelHeight(i: number): number {
		return Math.round(Math.min(420, Math.max(200, listH - i * step - TILE_H - 8)));
	}

	onDestroy(stay);

	function disarm(): void {
		armed = null;
		peek = null;
	}

	function clickAddress(t: FileTile, c: ListingCard, e: MouseEvent): void {
		// detail 0: a keyboard press. The focus showed the card first.
		if (armed !== c.id && e.detail !== 0) {
			toggle(t);
			return;
		}
		openListing(c, t);
	}

	function showCard(t: FileTile, c: ListingCard, e: Event): void {
		const r = (e.currentTarget as HTMLElement).getBoundingClientRect();
		const x = e instanceof PointerEvent ? e.clientX : r.left + Math.min(r.width, 40);
		peek = { tile: t.id, card: c, x, mid: r.top + r.height / 2 };
	}

	/**
	 * Open a listing of a tile. The card closes, an open tile folds, and the tile slides back until the pointer
	 * leaves it. The tile of a File that holds the listing then shows half out, and the listing panel opens left
	 * of it, with no overlap (the make-room shift of the map page).
	 */
	function openListing(c: ListingCard, t?: FileTile): void {
		peek = null;
		armed = null;
		collapse();
		if (t) rest = t.id;
		mapCommands.selectListing(c.id);
	}

	async function create(e: SubmitEvent): Promise<void> {
		e.preventDefault();
		const title = newTitle.trim();
		if (!title) return;
		busy = true;
		try {
			const { file } = await createFile(title, newKind);
			creating = false;
			newTitle = '';
			filesStore.open(file.id);
			filesStore.refresh();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function act(step: () => Promise<void>): Promise<void> {
		error = '';
		try {
			await step();
			filesStore.refresh();
		} catch (err) {
			error = errorText(err);
		}
	}

	function archive(t: FileTile): void {
		void act(async () => {
			await patchFile(t.id, { version: t.version, status: 'archived' });
			if (filesStore.openId === t.id) filesStore.close();
		});
	}

	function remove(t: FileTile): void {
		if (!confirm(`Delete the File "${t.title}"?`)) return;
		void act(async () => {
			await deleteFile(t.id);
			if (filesStore.openId === t.id) filesStore.close();
		});
	}

	/** The listing chips of a tile summary get the addresses of the tile as labels. */
	function chipRefs(list: ListingCard[]): Ref[] {
		return list.map((c) => ({ entity_type: 'listing' as const, entity_id: c.id, name: c.address }));
	}

	function openRef(type: string, id: number, t: FileTile): boolean {
		if (type !== 'listing') return false;
		openListing({ id } as ListingCard, t);
		return true;
	}

	function addressOf(c: ListingCard): string {
		return c.address ?? `Listing ${c.id}`;
	}
</script>

<div class="stack" data-testid="file-stack" aria-label="Files" role="region">
	<div class="head">
		<button
			type="button"
			class="tool"
			data-testid="files-new"
			aria-label="New File"
			title="New File"
			aria-expanded={creating}
			onclick={() => (creating = !creating)}><svg viewBox="0 0 16 16" width="15" height="15" aria-hidden="true"><path d="M9.5 1.5H4a1 1 0 00-1 1v11a1 1 0 001 1h8a1 1 0 001-1V5L9.5 1.5zM9.5 1.5V5H13M8 7.5v4.5M5.8 9.75h4.4" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" /></svg></button
		>
	</div>

	{#if creating}
		<form class="pop" onsubmit={create} use:dismiss={{ onclose: () => (creating = false), ignore: '[data-testid="files-new"]' }}>
			<input aria-label="Title" placeholder="Title" maxlength={MAX_TITLE} bind:value={newTitle} data-testid="files-new-title" />
			<select aria-label="Kind" bind:value={newKind}>
				{#each FILE_KINDS as k (k)}<option value={k}>{KIND_LABEL[k]}</option>{/each}
			</select>
			<button type="submit" class="primary" disabled={busy || !newTitle.trim()}>Create</button>
		</form>
	{/if}
	{#if error}<p class="error" role="alert">{error}</p>{/if}

	<ul class="tiles" bind:clientHeight={listH} aria-busy={loading}>
		{#each tiles as t, i (t.id)}
			{@const look = tileLook(t.id)}
			{@const open = t.id === filesStore.openId && filesStore.shown}
			{@const list = cards[keyOf(t)] ?? []}
			<li
				class="tile"
				class:open
				class:rest={rest === t.id}
				class:half={filesStore.pulled.includes(t.id)}
				class:expanded={expanded === t.id}
				class:fresh={t.research_new === true}
				data-fresh={t.research_new ? 'research' : undefined}
				data-pulled={filesStore.pulled.includes(t.id) ? 'half' : undefined}
				style:top={`${i * step}px`}
				style:z-index={i + 1}
				style:--panel-h={expanded === t.id ? `${panelHeight(i)}px` : '0px'}
				onpointerenter={() => (enter(t), stay())}
				onfocusin={() => want(t)}
				onpointerleave={() => leaveTile(t)}
			>
				<button type="button" class="hit" data-testid="file-tile" aria-current={open ? 'true' : undefined} title={t.title} onclick={() => toggle(t)}>
					<span class="spine fpat" data-pattern={look.pattern} style:--h={look.hue}>
						<span class="mono">{tileInitials(t.title)}</span>
						<span class="ptitle">{t.title}</span>
						<span class="marks">
							{#if t.unread}<span class="dot" title="Unread" aria-label="Unread"></span>{/if}
							{#if t.review?.state === 'open'}<span class="flag" data-testid="review-flag" title="In review" aria-label="In review">!</span>{/if}
							{#if t.visited_at}<span class="seen" data-testid="tile-visited" title="Visited" aria-label="Visited">✓</span>{/if}
						</span>
					</span>
					<span class="face fpat" data-pattern={look.pattern} style:--h={look.hue}>
						<span class="title">{t.title}</span>
						<span class="meta">
							<span>{KIND_LABEL[t.kind] ?? t.kind}</span>
							{#if t.visited_at}<span class="vbadge">Visited</span>{/if}
						</span>
						{#if t.excerpt}<span class="excerpt">{t.excerpt}</span>{/if}
					</span>
				</button>
				{#if expanded === t.id}
					<div class="panel" data-testid="tile-panel">
						{#if t.summary_md?.trim()}
							<h4>Executive summary</h4>
							<div class="sum" data-testid="tile-summary">
								<RichText text={t.summary_md} refs={chipRefs(list)} onref={(type, id) => openRef(type, id, t)} />
							</div>
						{/if}
						<h4>Listings ({list.length})</h4>
						<ul class="all" aria-label={`Each listing of ${t.title}`}>
							{#each list as c (c.id)}
								<li>
									<button
										type="button"
										class="addr"
										data-testid="tile-address"
										onpointermove={(e) => arm(t, c, e)}
										onpointerleave={disarm}
										onfocus={(e) => showCard(t, c, e)}
										onblur={() => (peek = null)}
										onclick={(e) => clickAddress(t, c, e)}>{addressOf(c)}</button
									>
								</li>
							{/each}
						</ul>
						<button type="button" class="less" data-testid="tile-show-less" onclick={collapse}>Show less</button>
					</div>
				{:else if list.length}
					<ul class="addrs" aria-label={`Listings of ${t.title}`}>
						{#each list.slice(0, TILE_ADDRESSES) as c (c.id)}
							<li>
								<button
									type="button"
									class="addr"
									data-testid="tile-address"
									onpointermove={(e) => arm(t, c, e)}
									onpointerleave={disarm}
									onfocus={(e) => showCard(t, c, e)}
									onblur={() => (peek = null)}
									onclick={(e) => clickAddress(t, c, e)}>{addressOf(c)}</button
								>
							</li>
						{/each}
						{#if list.length > TILE_ADDRESSES || t.summary_md?.trim()}
							<li>
								<button type="button" class="more-addrs" data-testid="tile-show-more" onclick={() => expand(t)}
									>Show more{list.length > TILE_ADDRESSES ? ` (+${list.length - TILE_ADDRESSES})` : ''}</button
								>
							</li>
						{/if}
					</ul>
				{/if}
				<span class="more" data-testid="file-tile-menu">
					<Menu
						label={`More for ${t.title}`}
						buttonClass="kebab"
						items={[
							{ label: 'Archive', run: () => archive(t) },
							{ label: 'Delete', danger: true, run: () => remove(t) }
						]}>⋮</Menu
					>
				</span>
			</li>
		{:else}
			{#if !loading}<li class="empty">No Files</li>{/if}
		{/each}
	</ul>
	{#if peek}
		<!-- Outside the tiles: a moved tile would move a fixed card with it. -->
		<div class="card" data-testid="address-card" style:left={`${cardLeft}px`} style:top={`${cardTop}px`} bind:offsetHeight={cardH} role="tooltip">
			{#if peek.card.thumb}
				<img src={peek.card.thumb} alt="" referrerpolicy="no-referrer" />
			{:else}
				<span class="noimg" aria-hidden="true">⌂</span>
			{/if}
			<span class="c-addr">{addressOf(peek.card)}</span>
			<span class="c-sub">{[peek.card.city, peek.card.price !== null ? price(peek.card.price) : ''].filter(Boolean).join(' · ')}</span>
		</div>
	{/if}
</div>

<svelte:window bind:innerWidth={winW} bind:innerHeight={winH} />

<style>
	/* Desktop: the tiles at the right edge. --peek is the part of each tile that shows. */
	.stack {
		--tile-w: 300px;
		--tile-h: 204px;
		--peek: 72px;
		position: absolute;
		/* Above the listing panel (15, earlier in the page): a half-pulled tile shows next to it. */
		z-index: 15;
		top: calc(64px + var(--safe-top));
		bottom: 36px;
		right: var(--safe-right);
		width: var(--tile-w);
		pointer-events: none;
		display: flex;
		flex-direction: column;
		align-items: flex-end;
	}
	.stack > :global(*) {
		pointer-events: auto;
	}
	.head {
		position: relative;
		width: var(--peek);
		display: flex;
		gap: 4px;
		justify-content: center;
		padding-bottom: 6px;
	}
	.tool {
		width: 30px;
		height: 30px;
		min-height: 30px;
		padding: 0;
		border-radius: 50%;
		display: grid;
		place-items: center;
		font-size: 1.2rem;
		line-height: 1;
		box-shadow: var(--shadow);
		background: var(--surface);
	}
	.pop {
		position: absolute;
		z-index: 60;
		top: 0;
		right: calc(var(--peek) + 8px);
		width: 260px;
		background: var(--surface);
		border: 1px solid var(--border);
		border-radius: var(--radius);
		box-shadow: var(--shadow);
		padding: 10px;
		display: flex;
		flex-wrap: wrap;
		gap: 6px;
	}
	.pop input {
		flex: 1 1 100%;
	}
	.pop select {
		flex: 1;
		width: auto;
	}
	.primary {
		background: var(--accent);
		color: var(--accent-text);
		border-color: var(--accent);
	}
	.error {
		margin: 0 8px 4px 0;
		max-width: 220px;
		color: var(--danger);
		background: var(--surface);
		border-radius: var(--radius);
		padding: 4px 8px;
		font-size: 0.82rem;
		box-shadow: var(--shadow);
	}
	.tiles {
		position: relative;
		flex: 1;
		min-height: 0;
		width: 100%;
		margin: 0;
		padding: 0;
		list-style: none;
		pointer-events: none;
	}
	.tile {
		position: absolute;
		left: 0;
		width: var(--tile-w);
		height: var(--tile-h);
		pointer-events: auto;
		border-radius: 14px 0 0 14px;
		box-shadow: -2px 3px 10px rgba(0, 0, 0, 0.18);
		transform: translateX(calc(var(--tile-w) - var(--peek)));
		/* Slide back first, then drop below the other tiles. */
		transition:
			transform 0.45s cubic-bezier(0.22, 0.8, 0.24, 1),
			box-shadow 0.45s ease,
			z-index 0s 0.45s;
	}
	.tile.open {
		transform: translateX(calc(var(--tile-w) - var(--peek) - 14px));
		box-shadow:
			0 0 0 2px var(--accent),
			-2px 3px 10px rgba(0, 0, 0, 0.2);
	}
	/* New research results that this person has not opened: a gentle glow pulses around the tile. */
	.tile.fresh .spine {
		animation: fresh 2.4s ease-in-out infinite;
	}
	@keyframes fresh {
		0%,
		100% {
			box-shadow: inset 0 0 0 0 transparent;
			filter: brightness(1);
		}
		50% {
			box-shadow: inset 0 0 0 3px var(--accent);
			filter: brightness(1.12);
		}
	}
	/* The selected listing is in this File: the tile slides half out, so the user sees which File holds it. */
	.tile.half {
		z-index: 300 !important;
		transform: translateX(calc((var(--tile-w) - var(--peek)) / 2));
		box-shadow:
			0 0 0 2px var(--accent),
			-4px 6px 18px rgba(0, 0, 0, 0.26);
		transition:
			transform 0.45s cubic-bezier(0.22, 0.8, 0.24, 1),
			box-shadow 0.45s ease,
			z-index 0s 0s;
	}
	.tile:not(.rest):hover,
	.tile:has(:focus-visible) {
		z-index: 500 !important;
		transform: translateX(0);
		box-shadow: -6px 8px 24px rgba(0, 0, 0, 0.3);
		transition:
			transform 0.45s cubic-bezier(0.22, 0.8, 0.24, 1) 0.05s,
			box-shadow 0.45s ease,
			z-index 0s 0s;
	}
	.hit {
		position: absolute;
		inset: 0;
		display: flex;
		align-items: stretch;
		height: auto;
		min-height: 0;
		padding: 0;
		border: none;
		border-radius: inherit;
		overflow: hidden;
		text-align: left;
		background: var(--surface);
		color: var(--text);
		cursor: pointer;
	}
	.spine {
		flex: none;
		width: var(--peek);
		display: flex;
		flex-direction: column;
		align-items: center;
		gap: 4px;
		padding-top: 7px;
		border-right: 2px solid var(--fline);
	}
	.mono {
		min-width: 30px;
		height: 22px;
		padding: 0 5px;
		border-radius: 11px;
		display: grid;
		place-items: center;
		background: color-mix(in srgb, var(--surface) 88%, transparent);
		color: var(--text);
		font-size: 0.72rem;
		font-weight: 750;
		letter-spacing: 0.03em;
	}
	.ptitle {
		display: none;
	}
	.marks {
		display: flex;
		gap: 3px;
		align-items: center;
	}
	.dot {
		width: 9px;
		height: 9px;
		border-radius: 50%;
		background: var(--accent);
		box-shadow: 0 0 0 2px var(--surface);
	}
	.flag,
	.seen {
		width: 18px;
		height: 18px;
		border-radius: 50%;
		display: grid;
		place-items: center;
		font-size: 0.72rem;
		font-weight: 800;
	}
	.flag {
		background: var(--warn-bg);
		color: var(--warn-text);
	}
	.seen {
		background: var(--surface);
		color: var(--accent);
	}
	/* The face: a light wash of the File color over its pattern keeps the text easy to read. */
	.face {
		flex: 1;
		min-width: 0;
		display: flex;
		flex-direction: column;
		gap: 3px;
		padding: 8px 30px 8px 10px;
		background-image: none;
		background-color: var(--fsoft);
	}
	.title {
		font-weight: 650;
		font-size: 0.92rem;
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}
	.meta {
		display: flex;
		gap: 6px;
		font-size: 0.74rem;
		color: var(--text-2);
	}
	.vbadge {
		color: var(--accent);
		font-weight: 650;
	}
	.excerpt {
		font-size: 0.78rem;
		color: var(--text-2);
		display: -webkit-box;
		-webkit-line-clamp: 2;
		line-clamp: 2;
		-webkit-box-orient: vertical;
		overflow: hidden;
	}
	/* A press between the addresses falls through to the tile button. */
	.addrs {
		pointer-events: none;
		position: absolute;
		left: calc(var(--peek) + 8px);
		right: 8px;
		bottom: 8px;
		margin: 0;
		padding: 0;
		list-style: none;
		display: flex;
		flex-direction: column;
		gap: 1px;
	}
	.addr {
		pointer-events: auto;
		min-height: 0;
		height: auto;
		padding: 1px 4px;
		border: none;
		border-radius: 6px;
		background: transparent;
		color: var(--accent);
		font-size: 0.78rem;
		font-weight: 550;
		text-align: left;
		width: 100%;
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}
	.addr::before {
		content: '⌂ ';
		color: var(--text-2);
	}
	.addr:hover,
	.addr:focus-visible {
		background: color-mix(in srgb, var(--accent) 12%, transparent);
		text-decoration: underline;
	}
	.more-addrs {
		pointer-events: auto;
		min-height: 0;
		height: auto;
		padding: 1px 4px;
		border: none;
		border-radius: 6px;
		background: transparent;
		font-size: 0.74rem;
		font-weight: 650;
		color: var(--text);
		text-decoration: underline;
		text-underline-offset: 2px;
	}
	.more-addrs:hover {
		background: color-mix(in srgb, var(--accent) 12%, transparent);
	}
	/* The open tile: it stays out, on top, and grows downward with the panel. */
	.tile.expanded {
		z-index: 600 !important;
		height: calc(var(--tile-h) + var(--panel-h));
		transform: translateX(0);
		transition:
			transform 0.45s cubic-bezier(0.22, 0.8, 0.24, 1),
			height 0.35s cubic-bezier(0.22, 0.8, 0.24, 1),
			z-index 0s 0s;
	}
	.tile.expanded .hit {
		bottom: auto;
		height: var(--tile-h);
		border-radius: 14px 0 0 0;
	}
	.panel {
		position: absolute;
		top: var(--tile-h);
		left: 0;
		right: 0;
		height: var(--panel-h);
		overflow-y: auto;
		overscroll-behavior: contain;
		padding: 6px 10px 10px calc(var(--peek) + 8px);
		background: var(--surface);
		border-top: 1px solid var(--border);
		border-radius: 0 0 0 14px;
		display: flex;
		flex-direction: column;
		gap: 4px;
		animation: panel-in 0.25s ease-out;
	}
	.panel h4 {
		margin: 4px 0 0;
		font-size: 0.72rem;
		text-transform: uppercase;
		letter-spacing: 0.05em;
		color: var(--text-2);
	}
	.sum {
		font-size: 0.82rem;
	}
	.all {
		margin: 0;
		padding: 0;
		list-style: none;
		display: flex;
		flex-direction: column;
		gap: 1px;
	}
	.less {
		align-self: flex-start;
		min-height: 28px;
		padding: 0 10px;
		border-radius: 999px;
		font-size: 0.78rem;
		margin-top: 4px;
	}
	@keyframes panel-in {
		from {
			opacity: 0;
		}
	}
	.more {
		position: absolute;
		top: 4px;
		right: 2px;
	}
	.more :global(.kebab) {
		min-height: 28px;
		width: 26px;
		padding: 0;
		border: none;
		background: none;
		font-size: 1.1rem;
		color: var(--text-2);
	}
	.card {
		position: fixed;
		z-index: 700;
		width: 210px;
		background: var(--surface);
		border: 1px solid var(--border);
		border-radius: var(--radius);
		box-shadow: var(--shadow);
		padding: 6px;
		display: flex;
		flex-direction: column;
		gap: 2px;
		pointer-events: none;
		animation: card-in 0.18s ease-out;
	}
	.card img,
	.noimg {
		width: 100%;
		height: 118px;
		object-fit: cover;
		border-radius: 6px;
		background: var(--surface-2);
	}
	.noimg {
		display: grid;
		place-items: center;
		font-size: 2rem;
		color: var(--text-2);
	}
	.c-addr {
		font-weight: 650;
		font-size: 0.85rem;
	}
	.c-sub {
		font-size: 0.78rem;
		color: var(--text-2);
	}
	@keyframes card-in {
		from {
			opacity: 0;
			transform: translateX(6px);
		}
	}
	.empty {
		position: absolute;
		right: 0;
		width: var(--peek);
		font-size: 0.75rem;
		text-align: center;
		color: var(--text-2);
	}
	@media (prefers-reduced-motion: reduce) {
		.tile,
		.tile:hover,
		.tile:has(:focus-visible),
		.tile.expanded {
			transition: none;
		}
		.card,
		.panel {
			animation: none;
		}
		/* With reduced motion, a still ring marks the new results. */
		.tile.fresh .spine {
			animation: none;
			box-shadow: inset 0 0 0 3px var(--accent);
		}
	}

	/* Phone: tile tabs in a strip at the bottom edge. The AiR bubble keeps the left corner. */
	@media (max-width: 799px) {
		.stack {
			/* Below the listing sheet, which covers the strip on a phone. */
			z-index: 14;
			top: auto;
			left: 76px;
			right: 8px;
			bottom: calc(6px + var(--safe-bottom));
			width: auto;
			height: 50px;
			flex-direction: row;
			align-items: flex-end;
			gap: 6px;
		}
		.head {
			width: auto;
			padding: 0 0 6px;
		}
		.pop {
			position: fixed;
			top: auto;
			bottom: calc(64px + var(--safe-bottom));
			left: 8px;
			right: 8px;
			width: auto;
		}
		.tiles {
			display: flex;
			gap: 6px;
			height: 100%;
			overflow-x: auto;
			overflow-y: hidden;
			scrollbar-width: none;
			pointer-events: auto;
		}
		.tiles::-webkit-scrollbar {
			display: none;
		}
		.tile,
		.tile.open,
		.tile.half,
		.tile:hover,
		.tile:has(:focus-visible) {
			position: relative;
			flex: none;
			top: auto !important;
			width: 136px;
			height: 46px;
			margin-top: 4px;
			border-radius: 12px 12px 0 0;
			transform: none;
			transition: none;
		}
		.tile.open,
		.tile.half {
			margin-top: 0;
			height: 50px;
		}
		.spine {
			width: 100%;
			flex-direction: row;
			align-items: flex-start;
			gap: 5px;
			padding: 6px 6px 0;
			border-right: none;
		}
		.ptitle {
			display: block;
			flex: 1;
			min-width: 0;
			padding: 2px 6px;
			border-radius: 8px;
			background: color-mix(in srgb, var(--surface) 88%, transparent);
			font-size: 0.75rem;
			font-weight: 650;
			overflow: hidden;
			text-overflow: ellipsis;
			white-space: nowrap;
		}
		.mono {
			display: none;
		}
		.face,
		.addrs,
		.more,
		.card {
			display: none;
		}
	}
</style>
