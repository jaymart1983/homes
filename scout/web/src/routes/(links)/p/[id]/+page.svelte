<!--
	Deep link /p/<place id> (DL-01). When the map layer shows the place, the map opens with the place selected.
	Else this page shows the place as text, with a link to its point on the map.
-->
<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { resolve } from '$app/paths';
	import { onMount } from 'svelte';
	import { api, errorText } from '../../../../lib/api';
	import { parseId, placeMapTarget, pointMapTarget } from '../../../../lib/links/deeplink';

	interface Place {
		id: number;
		name: string;
		category: string;
		status: string | null;
		address_line: string | null;
		city: string | null;
		state: string | null;
		review_state: string;
		lat: number | null;
		lon: number | null;
		hidden: boolean;
		on_map: boolean;
	}

	const id = parseId(page.params.id);
	let place = $state<Place | null>(null);
	let error = $state(id === null ? 'This place link is not valid. Check the link and try again.' : '');
	let mapHref = $derived(place && place.lat !== null && place.lon !== null ? pointMapTarget(place.lat, place.lon) : null);

	onMount(() => {
		if (id === null) return;
		const ctrl = new AbortController();
		api<{ place: Place }>(`/api/links/place/${id}`, { signal: ctrl.signal })
			.then((r) => {
				if (r.place.on_map && r.place.lat !== null && r.place.lon !== null) {
					// The target comes from lib/links/deeplink.ts.
					// eslint-disable-next-line svelte/no-navigation-without-resolve
					goto(placeMapTarget(r.place.id, r.place.lat, r.place.lon), { replaceState: true });
				} else {
					place = r.place;
				}
			})
			.catch((err) => {
				if (!ctrl.signal.aborted) error = errorText(err);
			});
		return () => ctrl.abort();
	});
</script>

<svelte:head><title>{place?.name ?? 'Place'} · Scout Guide</title></svelte:head>

<main class="page">
	{#if error}
		<h1>Place</h1>
		<div class="card" role="alert" data-testid="link-error">
			<p>{error}</p>
			<p><a href={resolve('/')}>Open the map</a></p>
		</div>
	{:else if place}
		<h1 data-testid="place-name">{place.name}</h1>
		<div class="card" data-testid="place-view">
			<p>{place.category}{place.status ? ` · ${place.status}` : ''}</p>
			{#if place.address_line || place.city}
				<p>{[place.address_line, place.city, place.state].filter(Boolean).join(', ')}</p>
			{/if}
			<p class="muted">
				{place.hidden ? 'This place is hidden. The map does not show it.' : 'The map layers of this phase do not show this place.'}
			</p>
			{#if mapHref}
				<!-- The href comes from lib/links/deeplink.ts. -->
				<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
				<p><a href={mapHref} data-testid="point-on-map">Show the point on the map</a></p>
			{/if}
		</div>
	{:else}
		<p class="muted" role="status">Opening the place…</p>
	{/if}
</main>
