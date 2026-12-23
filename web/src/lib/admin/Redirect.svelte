<!-- An old page path. The page replaces its history entry with the new path. The query and the hash stay, unless keepQuery is false. -->
<script lang="ts">
	import { onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';

	type Target =
		| '/'
		| '/profile'
		| '/admin/settings'
		| '/admin/jobs'
		| '/admin/data'
		| '/admin/data/review'
		| '/admin/data/changes'
		| '/admin/data/quotes';
	let { to, keepQuery = true }: { to: Target; keepQuery?: boolean } = $props();

	onMount(() => {
		const rest = keepQuery ? page.url.search + page.url.hash : '';
		// eslint-disable-next-line svelte/no-navigation-without-resolve -- resolve(to) makes the path. The query and the hash follow it.
		void goto(resolve(to) + rest, { replaceState: true });
	});
</script>

<main class="page"><p class="muted">Loading…</p></main>
