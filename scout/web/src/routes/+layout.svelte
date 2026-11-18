<!--
	App shell (AIR-PLAN S2): session gate, then one of two forms.
	- The map at "/": the AiR dock in place of a nav bar, the Profile button, and the map.
	- Each other path: the page in the page frame, full screen, with Cancel and OK back to the map. No dock.
	The app runs at the site root.
-->
<script lang="ts">
	import '../app.css';
	import { onMount, type Snippet } from 'svelte';
	import { onNavigate } from '$app/navigation';
	import { page } from '$app/state';
	import AirDock from '../lib/air/AirDock.svelte';
	import Login from '../lib/components/Login.svelte';
	import PageFrame from '../lib/shell/PageFrame.svelte';
	import ProfileMenu from '../lib/shell/ProfileMenu.svelte';
	import { pageFrame } from '../lib/shell/frame.svelte';
	import { frameTitle, isBarePath, isMapPath } from '../lib/shell/paths';
	import { session } from '../lib/session.svelte';
	import { theme } from '../lib/theme.svelte';

	let { children }: { children: Snippet } = $props();

	const onMap = $derived(isMapPath(page.url.pathname));
	const bare = $derived(isBarePath(page.url.pathname));

	onMount(() => {
		theme.init();
		session.load();
	});

	// Each page sets its own frame title and OK action. A move to an other path clears them.
	onNavigate((nav) => {
		if (nav.from?.url.pathname !== nav.to?.url.pathname) pageFrame.reset();
	});
</script>

{#if session.phase === 'loading'}
	<main class="center"><p class="muted">Loading…</p></main>
{:else if session.phase === 'offline'}
	<main class="center">
		<div class="card">
			<p>The app cannot reach the server.</p>
			<button class="primary" onclick={() => session.load()}>Try again</button>
		</div>
	</main>
{:else if session.phase === 'anonymous'}
	<Login />
{:else if bare}
	{@render children()}
{:else if onMap}
	<AirDock />
	<div class="content map">{@render children()}</div>
	<ProfileMenu />
{:else}
	<PageFrame title={pageFrame.title ?? frameTitle(page.url.pathname)} onok={pageFrame.onok}>
		{@render children()}
	</PageFrame>
{/if}

<style>
	.center {
		min-height: 100%;
		display: grid;
		place-items: center;
		padding: 16px;
	}
	.content {
		position: fixed;
		inset: 0;
		overflow: hidden;
		/* The map follows the AiR dock when it folds and unfolds. */
		transition:
			left 0.2s ease,
			bottom 0.2s ease;
	}
	@media (prefers-reduced-motion: reduce) {
		.content {
			transition: none;
		}
	}
	/* The map control group at the top right goes below the Profile button. */
	.content :global(.maplibregl-ctrl-top-right) {
		top: calc(var(--shell-corner) - 8px + var(--safe-top));
	}
	@media (max-width: 799px) {
		.content {
			bottom: var(--dock-h);
		}
	}
	@media (min-width: 800px) {
		.content {
			left: var(--dock-w);
		}
	}
</style>
