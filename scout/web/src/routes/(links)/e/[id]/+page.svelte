<!--
	Deep link /e/<event id> (DL-01): the event page. Phase 2 has no event layer on the map.
	The page shows the event as text, a link to its point on the map and "Add note" for the Scouting plan.
	The page shows no source URL, no image and no description of the source.
-->
<script lang="ts">
	import { page } from '$app/state';
	import { resolve } from '$app/paths';
	import { onMount } from 'svelte';
	import { api, errorText } from '../../../../lib/api';
	import { parseId, pointMapTarget } from '../../../../lib/links/deeplink';

	interface EventView {
		id: number;
		title: string;
		category: string;
		starts_at: string;
		ends_at: string | null;
		all_day: boolean;
		tz: string;
		status: string;
		review_state: string;
		venue_text: string | null;
		venue_place_id: number | null;
		venue_name: string | null;
		city_area_name: string | null;
		lat: number | null;
		lon: number | null;
		hidden: boolean;
		ai_added: boolean;
	}

	const id = parseId(page.params.id);
	let event = $state<EventView | null>(null);
	let error = $state(id === null ? 'This event link is not valid. Check the link and try again.' : '');
	let mapHref = $derived(event && event.lat !== null && event.lon !== null ? pointMapTarget(event.lat, event.lon) : null);

	function when(e: EventView): string {
		const opts: Intl.DateTimeFormatOptions = e.all_day
			? { timeZone: e.tz, dateStyle: 'full' }
			: { timeZone: e.tz, dateStyle: 'full', timeStyle: 'short' };
		try {
			const fmt = new Intl.DateTimeFormat('en-US', opts);
			const start = fmt.format(new Date(e.starts_at));
			return e.ends_at ? `${start} to ${fmt.format(new Date(e.ends_at))}` : start;
		} catch {
			return e.starts_at;
		}
	}

	onMount(() => {
		if (id === null) return;
		const ctrl = new AbortController();
		api<{ event: EventView }>(`/api/links/event/${id}`, { signal: ctrl.signal })
			.then((r) => (event = r.event))
			.catch((err) => {
				if (!ctrl.signal.aborted) error = errorText(err);
			});
		return () => ctrl.abort();
	});
</script>

<svelte:head><title>{event?.title ?? 'Event'} · Scout Guide</title></svelte:head>

<main class="page">
	{#if error}
		<h1>Event</h1>
		<div class="card" role="alert" data-testid="link-error">
			<p>{error}</p>
			<p><a href={resolve('/')}>Open the map</a></p>
		</div>
	{:else if event}
		<h1 data-testid="event-title">{event.title}</h1>
		<div class="card" data-testid="event-view">
			<p data-testid="event-when">{when(event)}</p>
			<p>{event.category}{event.status !== 'scheduled' ? ` · ${event.status}` : ''}</p>
			{#if event.venue_name || event.venue_text}<p>Venue: {event.venue_name ?? event.venue_text}</p>{/if}
			{#if event.city_area_name}<p>{event.city_area_name}</p>{/if}
			{#if event.ai_added}<p class="muted" data-testid="event-ai-added">AI added{event.review_state === 'unreviewed' ? ', not reviewed' : ''}</p>{/if}
			{#if event.hidden}<p class="muted">This event is hidden.</p>{/if}
			<p class="links">
				{#if mapHref}
					<!-- The href comes from lib/links/deeplink.ts. -->
					<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
					<a href={mapHref} data-testid="point-on-map">Show on the map</a>
				{/if}
				<!-- The path comes from resolve(). The query names the record of the new note. -->
				<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
				<a href={`${resolve('/plan')}?add=event:${event.id}`}>Add note</a>
			</p>
		</div>
	{:else}
		<p class="muted" role="status">Opening the event…</p>
	{/if}
</main>

<style>
	.links {
		display: flex;
		gap: 16px;
		flex-wrap: wrap;
	}
</style>
