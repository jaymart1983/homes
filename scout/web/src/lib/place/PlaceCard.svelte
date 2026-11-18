<!--
	Place card (PLAN.md section 9.4, work package UI-02): category, open status with its reason,
	"Mark closed" and "Mark open" (the vote of this person, with an audit row on the server),
	"Open in Google Maps", contact data, the source attribution.
	No rating (owner decision). Google photos with their attributions load only when the card opens
	(./PlacePhotos.svelte, owner 2026-11-18). Each outside link opens only on a tap.
	Location check (./location.ts): "Location unverified" with "Hide" for a suspect point, a small
	"Wrong location" action, and "Undo" after a report.
-->
<script lang="ts">
	import AddToFiles from '../files/AddToFiles.svelte';
	import PlacePhotos from './PlacePhotos.svelte';
	import { errorText } from '../api';
	import { LEGACY_NOTE } from '../map/config';
	import { loadStatus, reportWrongLocation, sendVote, undoWrongLocation } from './api';
	import { locationView, readLocation } from './location';
	import { googleMapsUrl, linkHost, safeExternal } from './links';
	import { isStatus, reasonLine, STATUS_LABEL, voteLines, type PlaceStatus, type StatusPayload } from './status';

	interface Props {
		placeId: number;
		properties: Record<string, unknown>;
		point: [number, number] | null;
		categoryLabel: string;
		onclose: () => void;
		onstatus: (id: number, status: PlaceStatus) => void;
		onhidden?: (id: number, hidden: boolean) => void;
	}
	let { placeId, properties, point, categoryLabel, onclose, onstatus, onhidden }: Props = $props();

	let st = $state<StatusPayload | null>(null);
	let loadError = $state('');
	let busy = $state(false);
	let voteError = $state('');

	$effect(() => {
		const id = placeId;
		st = null;
		loadError = '';
		voteError = '';
		const ctrl = new AbortController();
		loadStatus(id, ctrl.signal)
			.then((r) => (st = r))
			.catch((err) => {
				if (!ctrl.signal.aborted) loadError = errorText(err);
			});
		return () => ctrl.abort();
	});

	function text(v: unknown): string {
		return v === null || v === undefined ? '' : String(v).trim();
	}

	let status = $derived<PlaceStatus>(st?.status ?? (isStatus(properties.status) ? properties.status : 'unknown'));
	let mine = $derived(st?.votes.person?.by_me ? st.votes.person.status : null);
	let address = $derived([text(properties.address_line), text(properties.city), text(properties.state)].filter(Boolean).join(', '));
	let maps = $derived(
		googleMapsUrl({
			name: properties.name,
			address_line: properties.address_line,
			city: properties.city,
			state: properties.state,
			lon: point?.[0],
			lat: point?.[1],
			google_place_id: properties.google_place_id
		})
	);
	let website = $derived(safeExternal(properties.website));
	let attribution = $derived(Array.isArray(properties.attribution) ? properties.attribution.map(text).filter(Boolean) : []);

	let loc = $derived(st ? readLocation(st.location) : null);
	let locView = $derived(locationView(loc));

	async function reportLocation() {
		if (busy) return;
		busy = true;
		voteError = '';
		try {
			const r = await reportWrongLocation(placeId);
			st = r;
			onstatus(placeId, r.status);
			onhidden?.(placeId, true);
		} catch (err) {
			voteError = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function undoLocation() {
		const id = loc?.report_change_set_id;
		if (busy || !id) return;
		busy = true;
		voteError = '';
		try {
			const r = await undoWrongLocation(placeId, id);
			st = r;
			onstatus(placeId, r.status);
			onhidden?.(placeId, false);
		} catch (err) {
			voteError = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function vote(v: 'open' | 'closed' | null) {
		if (busy) return;
		busy = true;
		voteError = '';
		try {
			const r = await sendVote(placeId, v);
			st = r;
			onstatus(placeId, r.status);
		} catch (err) {
			voteError = errorText(err);
		} finally {
			busy = false;
		}
	}
</script>

<aside class="panel" aria-label="Place" data-testid="place-card">
	<button class="close" onclick={onclose} aria-label="Close">×</button>
	<p class="kind">{categoryLabel}</p>
	<h2>{text(properties.name) || categoryLabel}</h2>
	{#if address}<p>{address}</p>{/if}
	<PlacePhotos {placeId} />
	<AddToFiles link={{ place_id: placeId }} title={text(properties.name) || categoryLabel} kind="note" />

	<div class="status">
		<span class="pill {status}" data-testid="place-status">{STATUS_LABEL[status]}</span>
		{#if st}
			<span class="reason" data-testid="place-reason">{reasonLine(st)}</span>
		{:else if loadError}
			<span class="error" role="alert">{loadError}</span>
		{:else}
			<span class="muted">Loading the status…</span>
		{/if}
	</div>

	{#if locView.note}
		<p class="locnote" data-testid="location-note" title={locView.title}>
			<span>{locView.note}</span>
			{#if locView.hide}
				<button class="link" disabled={busy} onclick={reportLocation} data-testid="location-hide">Hide</button>
			{/if}
			{#if locView.undo}
				<button class="link" disabled={busy} onclick={undoLocation} data-testid="location-undo">Undo</button>
			{/if}
		</p>
	{/if}

	<div class="votes" role="group" aria-label="Your vote">
		<button class:on={mine === 'closed'} aria-pressed={mine === 'closed'} disabled={busy || !st} onclick={() => vote('closed')}>
			Mark closed
		</button>
		<button class:on={mine === 'open'} aria-pressed={mine === 'open'} disabled={busy || !st} onclick={() => vote('open')}>
			Mark open
		</button>
		{#if mine}
			<button class="link" disabled={busy} onclick={() => vote(null)}>Clear my mark</button>
		{/if}
		{#if locView.report}
			<button class="link small" disabled={busy} onclick={reportLocation} title="Hide this place for both of you" data-testid="location-report">
				Wrong location
			</button>
		{/if}
	</div>
	{#if voteError}<p class="error" role="alert">{voteError}</p>{/if}
	{#if st && voteLines(st).length}
		<details>
			<summary>Each vote</summary>
			<ul class="lines" data-testid="place-votes">
				{#each voteLines(st) as l (l.key)}<li>{l.text}</li>{/each}
			</ul>
		</details>
	{/if}

	<p class="links">
		{#if maps}
			<!-- An outside link that opens only on a tap. resolve() is for app routes only. -->
			<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
			<a class="button" href={maps} target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer" data-testid="google-maps-link">
				Open in Google Maps
			</a>
		{/if}
	</p>
	{#if properties.phone}<p>Phone: {text(properties.phone)}</p>{/if}
	{#if text(properties.alcohol_licence)}<p data-testid="alcohol-licence">Licence: {text(properties.alcohol_licence)}</p>{/if}
	{#if website}
		<p>
			Website:
			<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
			<a href={website} target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">{linkHost(website)}</a>
		</p>
	{:else if properties.website}
		<p class="mono small">Website: {text(properties.website)}</p>
	{/if}
	{#if properties.legacy}<p class="note">{LEGACY_NOTE}</p>{/if}
	{#if attribution.length}<p class="muted small">{attribution.join(' · ')}</p>{/if}
</aside>

<style>
	.panel {
		position: absolute;
		z-index: 15;
		background: var(--surface);
		box-shadow: var(--shadow);
		padding: 16px;
		overflow-y: auto;
		left: 8px;
		right: 8px;
		bottom: 8px;
		max-height: 60%;
		border-radius: var(--radius);
	}
	@media (min-width: 800px) {
		.panel {
			left: auto;
			right: calc(8px + var(--files-w, 0px));
			top: 72px;
			bottom: 12px;
			width: 360px;
			max-height: none;
		}
	}
	.close {
		position: absolute;
		top: 4px;
		right: 4px;
		width: var(--touch);
		padding: 0;
		border: none;
		background: none;
		font-size: 1.6rem;
	}
	.kind {
		color: var(--text-2);
		font-size: 0.85rem;
		margin: 0 0 4px;
	}
	h2 {
		padding-right: 40px;
		margin: 0 0 6px;
	}
	.status {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 8px;
		margin: 10px 0;
	}
	.pill {
		border-radius: 999px;
		padding: 3px 10px;
		font-weight: 600;
		font-size: 0.85rem;
		border: 1px solid var(--border);
	}
	.pill.open {
		background: var(--campground);
		color: #fff;
		border-color: transparent;
	}
	.pill.closed {
		background: var(--danger);
		color: #fff;
		border-color: transparent;
	}
	.reason {
		font-size: 0.9rem;
	}
	.votes {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
	}
	.votes button {
		padding: 0 14px;
	}
	.votes button.on {
		border-color: var(--accent);
		color: var(--accent);
		font-weight: 600;
	}
	.votes .link {
		border: none;
		background: none;
		text-decoration: underline;
	}
	.locnote {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 8px;
		margin: 0 0 10px;
		padding: 6px 10px;
		border: 1px solid var(--border);
		border-radius: var(--radius);
		font-size: 0.9rem;
		font-weight: 600;
	}
	.locnote .link {
		border: none;
		background: none;
		text-decoration: underline;
		padding: 0 6px;
	}
	.lines {
		padding-left: 18px;
		font-size: 0.9rem;
		margin: 6px 0;
	}
	details {
		margin-top: 8px;
	}
	summary {
		/* A 44-pixel touch target that keeps the open and closed marker. */
		padding: 12px 0;
		cursor: pointer;
	}
	.links {
		margin: 12px 0 8px;
	}
	.button {
		display: inline-flex;
		align-items: center;
		min-height: var(--touch);
		padding: 0 14px;
		border: 1px solid var(--border);
		border-radius: var(--radius);
		text-decoration: none;
		color: var(--accent);
		font-weight: 600;
	}
	.small {
		font-size: 0.85rem;
	}
</style>
