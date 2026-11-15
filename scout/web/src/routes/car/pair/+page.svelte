<!--
	/car/pair (AA-01). The QR code of Settings > Car app points to this path.
	The Scout Android app opens the link itself (App Link). This page shows only when a browser opened it.
	The page reads the car code from the URL fragment and offers the link to the Android app.
	It does not send the code to the server.
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { codeFromHash, phoneLink } from '../../../lib/car/car';

	let link = $state<string | null>(null);
	let ready = $state(false);

	onMount(() => {
		const code = codeFromHash(window.location.hash);
		link = code ? phoneLink(code) : null;
		ready = true;
	});
</script>

<svelte:head><title>Car app · Scout Guide</title></svelte:head>

<main class="page">
	<h1>Car app</h1>
	{#if ready}
		{#if link}
			<p><a href={link} rel="external noopener noreferrer" data-testid="car-open-app">Open in the Scout app</a></p>
		{:else}
			<p class="error" role="alert">No car code</p>
		{/if}
	{/if}
</main>
