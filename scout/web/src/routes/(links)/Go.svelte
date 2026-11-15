<!--
	Deep link step (DL-01): open the in-app view of a link and replace the history entry.
	The root layout shows the login first when there is no session. The link path stays in the address bar
	during the login, so this component runs after the login and the target is kept.
	A link with a bad id or slug shows a message and a link to the map.
-->
<script lang="ts">
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { onMount } from 'svelte';

	let { target, what }: { target: string | null; what: string } = $props();

	onMount(() => {
		if (target === null) return;
		// The target comes from lib/links/deeplink.ts: an app path with a checked query.
		// eslint-disable-next-line svelte/no-navigation-without-resolve
		goto(target, { replaceState: true });
	});
</script>

<svelte:head><title>Link · Scout Guide</title></svelte:head>

<main class="page">
	{#if target === null}
		<h1>Link not valid</h1>
		<div class="card" role="alert" data-testid="link-error">
			<p>This {what} link is not valid. Check the link and try again.</p>
			<p><a href={resolve('/')}>Open the map</a></p>
		</div>
	{:else}
		<p class="muted" role="status">Opening the {what}…</p>
	{/if}
</main>
