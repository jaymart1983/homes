<!--
	Event card (PLAN.md section 9.4, work package UI-02). One pin is one series.
	- More than one pin under the finger (for example a venue with many shows): a list first.
	- The card shows the time in the event time zone, the dates of the series, the venue, the links
	  (event page, tickets, Google Maps) and the source. No event image (E-7). Text only.
-->
<script lang="ts">
	import { errorText } from '../api';
	import { loadEvent, type EventDetail, type EventPin } from './api';
	import { eventTime } from './dates';
	import { googleMapsUrl, linkHost, safeExternal } from './links';

	interface Props {
		pins: EventPin[];
		onclose: () => void;
	}
	let { pins, onclose }: Props = $props();

	const SHOW_DATES = 12;

	let chosen = $state<number | null>(null);
	let ev = $state<EventDetail | null>(null);
	let error = $state('');
	let allDates = $state(false);

	// A single pin opens its event at once.
	let current = $derived(chosen ?? (pins.length === 1 ? pins[0].id : null));

	$effect(() => {
		const id = current;
		ev = null;
		error = '';
		allDates = false;
		if (id === null) return;
		const ctrl = new AbortController();
		loadEvent(id, ctrl.signal)
			.then((r) => (ev = r))
			.catch((err) => {
				if (!ctrl.signal.aborted) error = errorText(err);
			});
		return () => ctrl.abort();
	});

	let url = $derived(ev ? safeExternal(ev.url) : null);
	let tickets = $derived(ev ? ev.ticket_urls.map(safeExternal).filter((u): u is string => !!u) : []);
	let maps = $derived(
		ev
			? googleMapsUrl({ name: ev.venue, address_line: ev.venue_address, city: ev.venue_city, state: ev.venue_state, lat: ev.lat, lon: ev.lon })
			: null
	);
	let dates = $derived(ev ? (allDates ? ev.occurrences : ev.occurrences.slice(0, SHOW_DATES)) : []);
</script>

<aside class="panel" aria-label="Event" data-testid="event-card">
	<button class="close" onclick={onclose} aria-label="Close">×</button>
	{#if current === null}
		<p class="kind">Events here</p>
		<h2>{pins.length} events</h2>
		<ul class="pick">
			{#each pins as p (p.id)}
				<li>
					<button onclick={() => (chosen = p.id)} data-testid="event-pick">
						<span class="t">{p.title}</span>
						<span class="muted small">
							{eventTime(p.starts_at, { allDay: p.all_day, tz: p.tz })}{p.count > 1 ? ` · ${p.count} dates` : ''}{p.status === 'cancelled' ? ' · cancelled' : ''}
						</span>
					</button>
				</li>
			{/each}
		</ul>
	{:else}
		{#if pins.length > 1}
			<button class="back" onclick={() => (chosen = null)}>‹ All events here</button>
		{/if}
		{#if error}
			<p class="error" role="alert">{error}</p>
		{:else if !ev}
			<p class="muted">Loading the event…</p>
		{:else}
			<p class="kind">Event · {ev.category}{ev.review_state === 'unreviewed' ? ' · not reviewed' : ''}</p>
			<h2>{ev.title}</h2>
			{#if ev.status !== 'scheduled'}<p class="note" data-testid="event-status">This event is {ev.status}.</p>{/if}
			<p data-testid="event-time">{eventTime(ev.starts_at, { allDay: ev.all_day, tz: ev.tz, endsAt: ev.ends_at })}</p>
			{#if ev.venue}<p>{[ev.venue, ev.venue_address, ev.venue_city].filter(Boolean).join(', ')}</p>{/if}
			{#if ev.occurrences.length > 1}
				<h3>{ev.occurrences.length} dates in this series</h3>
				<ul class="dates" data-testid="event-dates">
					{#each dates as o (o.id)}
						<li class:here={o.id === ev.id} class:cancelled={o.status === 'cancelled'}>
							{eventTime(o.starts_at, { allDay: ev.all_day, tz: ev.tz })}{o.status !== 'scheduled' ? ` (${o.status})` : ''}
						</li>
					{/each}
				</ul>
				{#if ev.occurrences.length > SHOW_DATES && !allDates}
					<button class="link" onclick={() => (allDates = true)}>Show each date</button>
				{/if}
			{/if}
			<p class="links">
				<!-- Outside links that open only on a tap. resolve() is for app routes only. -->
				{#if url}
					<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
					<a class="button" href={url} target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">Event page</a>
				{/if}
				{#each tickets as t, i (i)}
					<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
					<a class="button" href={t} target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">
						Tickets{tickets.length > 1 ? ` (${linkHost(t)})` : ''}
					</a>
				{/each}
				{#if maps}
					<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
					<a class="button" href={maps} target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">Open in Google Maps</a>
				{/if}
			</p>
			{#if ev.description}<p class="desc">{ev.description}</p>{/if}
			<p class="muted small">{ev.attribution || ev.source}</p>
		{/if}
	{/if}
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
		text-transform: capitalize;
	}
	h2 {
		padding-right: 40px;
		margin: 0 0 6px;
	}
	h3 {
		font-size: 0.95rem;
		margin: 12px 0 4px;
	}
	.pick {
		list-style: none;
		padding: 0;
		margin: 8px 0 0;
		display: flex;
		flex-direction: column;
		gap: 6px;
	}
	.pick button {
		width: 100%;
		text-align: left;
		display: flex;
		flex-direction: column;
		align-items: flex-start;
		padding: 8px 12px;
	}
	.pick .t {
		font-weight: 600;
	}
	.back,
	.link {
		border: none;
		background: none;
		padding: 0;
		text-decoration: underline;
	}
	.dates {
		padding-left: 18px;
		font-size: 0.9rem;
		margin: 4px 0;
	}
	.dates .here {
		font-weight: 600;
	}
	.dates .cancelled {
		text-decoration: line-through;
	}
	.links {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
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
	.desc {
		white-space: pre-line;
		font-size: 0.95rem;
	}
	.small {
		font-size: 0.85rem;
	}
</style>
