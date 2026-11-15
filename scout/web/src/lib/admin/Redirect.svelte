<!-- An old page path. The page replaces its history entry with the new path. The query and the hash stay. -->
<script lang="ts">
	import { onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';

	type Target =
		| '/admin/settings'
		| '/admin/profile'
		| '/admin/jobs'
		| '/admin/data'
		| '/admin/data/review'
		| '/admin/data/changes'
		| '/admin/data/quotes';
	let { to }: { to: Target } = $props();

	onMount(() => {
		// eslint-disable-next-line svelte/no-navigation-without-resolve -- resolve(to) makes the path. The query and the hash follow it.
		void goto(resolve(to) + page.url.search + page.url.hash, { replaceState: true });
	});
</script>

<main class="page"><p class="muted">Loading…</p></main>
