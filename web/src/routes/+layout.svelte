<!--
	App shell (AIR-PLAN S2): session gate, then one of two forms.
	- The map at "/": the Profile button and the map. The map page holds the AiR bubble and the File tiles.
	  The banners "Install app" and "Get alerts" show on the map only (lib/pwa/AppPrompts.svelte).
	- Each other path: the page in the page frame, full screen, with Cancel and OK back to the map. No AiR.
	The app runs at the site root.
-->
<script lang="ts">
	import '../app.css';
	import { onMount, type Snippet } from 'svelte';
	import { onNavigate } from '$app/navigation';
	import { page } from '$app/state';
	import Login from '../lib/components/Login.svelte';
	import ReconnectToast from '../lib/components/ReconnectToast.svelte';
	import { installTooltips } from '../lib/components/tooltip';
	import AppPrompts from '../lib/pwa/AppPrompts.svelte';
	import PwaInstallBanner from '../../vendor/mwap-ui/src/lib/components/PwaInstallBanner.svelte';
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
		const stopTheme = theme.init();
		session.load();
		if ('serviceWorker' in navigator) {
			navigator.serviceWorker.register('/sw.js').catch(() => {});
		}
		// One tooltip for each control that shows only a symbol (owner, 2026-11-18).
		const stopTooltips = installTooltips();
		return () => {
			stopTheme();
			stopTooltips();
		};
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
	<div class="content map">{@render children()}</div>
	<ProfileMenu />
	<div class="pwa-overlay">
		<PwaInstallBanner appName="Homes" logoSrc="/icon-192.png" />
	</div>
	<AppPrompts />
{:else}
	<PageFrame title={pageFrame.title ?? frameTitle(page.url.pathname)} onok={pageFrame.onok}>
		<PwaInstallBanner appName="Homes" logoSrc="/icon-192.png" />
		{@render children()}
	</PageFrame>
{/if}
<ReconnectToast />

<style>
	.center {
		min-height: 100%;
		display: grid;
		place-items: center;
		padding: 16px;
	}
	/* The map fills the window. Each panel floats over it. */
	.content {
		position: fixed;
		inset: 0;
		overflow: clip;
	}
	.pwa-overlay {
		position: fixed;
		z-index: 25;
		left: calc(56px + var(--safe-left));
		right: calc(8px + var(--safe-right));
		top: calc(4px + var(--safe-top));
		pointer-events: none;
	}
	.pwa-overlay :global(.pwa-banner) {
		pointer-events: auto;
		margin: 0;
	}
</style>
