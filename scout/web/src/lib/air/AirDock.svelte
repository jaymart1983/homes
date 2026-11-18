<!-- The AiR dock in place of the nav bar (AIR-PLAN 3.2). Owner: stream S3 (AiR).
	Desktop: a left dock of 380 px that collapses to a 56 px rail.
	Phone (below 800 px): a bottom bar that opens a sheet.
	The dock sets the CSS variable --air-dock-w on the document root, so the layout can make room. -->
<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import AirThread from './AirThread.svelte';

	const WIDE = 380;
	const RAIL = 56;
	const KEY = 'scout.airDock';

	let collapsed = $state(false);
	let phone = $state(false);
	let sheetOpen = $state(false);
	let query: MediaQueryList | null = null;

	function apply(): void {
		const w = phone ? 0 : collapsed ? RAIL : WIDE;
		document.documentElement.style.setProperty('--air-dock-w', `${w}px`);
	}

	function onMedia(): void {
		phone = !!query?.matches;
		apply();
	}

	onMount(() => {
		try {
			collapsed = localStorage.getItem(KEY) === 'rail';
		} catch {
			collapsed = false;
		}
		query = window.matchMedia('(max-width: 799px)');
		query.addEventListener('change', onMedia);
		onMedia();
	});

	onDestroy(() => {
		query?.removeEventListener('change', onMedia);
		if (typeof document !== 'undefined') document.documentElement.style.removeProperty('--air-dock-w');
	});

	function toggle(): void {
		collapsed = !collapsed;
		try {
			localStorage.setItem(KEY, collapsed ? 'rail' : 'open');
		} catch {
			// Storage can be off. The state stays for this page only.
		}
		apply();
	}
</script>

{#if phone}
	<div class="air-dock phone" class:open={sheetOpen} data-testid="air-dock">
		{#if sheetOpen}
			<div class="sheet">
				<button class="grab" onclick={() => (sheetOpen = false)} aria-label="Close AiR" title="Close">▾</button>
				<AirThread />
			</div>
		{:else}
			<button class="bar" onclick={() => (sheetOpen = true)} data-testid="air-open" title="Open AiR">Ask AiR…</button>
		{/if}
	</div>
{:else}
	<aside class="air-dock desk" class:rail={collapsed} data-testid="air-dock">
		<button class="toggle" onclick={toggle} aria-label={collapsed ? 'Open AiR' : 'Collapse AiR'} title={collapsed ? 'Open AiR' : 'Collapse'}>
			{collapsed ? '»' : '«'}
		</button>
		{#if !collapsed}
			<AirThread />
		{:else}
			<button class="rail-label" onclick={toggle} title="Open AiR">AiR</button>
		{/if}
	</aside>
{/if}

<style>
	.desk {
		position: fixed;
		top: 0;
		bottom: 0;
		left: var(--safe-left, 0px);
		width: 380px;
		z-index: 20;
		background: var(--surface);
		border-right: 1px solid var(--border);
		box-shadow: var(--shadow);
		display: flex;
		flex-direction: column;
		padding-top: var(--safe-top, 0px);
	}
	.desk.rail {
		width: 56px;
		align-items: center;
	}
	.toggle {
		position: absolute;
		top: calc(6px + var(--safe-top, 0px));
		right: 6px;
		z-index: 1;
		background: transparent;
		border: none;
		color: var(--text-2);
		cursor: pointer;
		font-size: 1rem;
	}
	.desk.rail .toggle {
		position: static;
		margin-top: 8px;
	}
	.rail-label {
		writing-mode: vertical-rl;
		margin-top: 12px;
		background: transparent;
		border: none;
		color: var(--text);
		font-weight: 600;
		cursor: pointer;
	}
	.desk :global(.air-thread .bar) {
		padding-right: 32px;
	}
	.phone {
		position: fixed;
		left: 0;
		right: 0;
		bottom: 0;
		z-index: 30;
	}
	.bar {
		display: block;
		width: calc(100% - 16px);
		margin: 0 8px calc(8px + var(--safe-bottom, 0px));
		min-height: var(--touch, 44px);
		text-align: left;
		padding: 8px 14px;
		border-radius: 999px;
		border: 1px solid var(--border);
		background: var(--surface);
		color: var(--text-2);
		box-shadow: var(--shadow);
	}
	.sheet {
		height: 75vh;
		background: var(--surface);
		border-top: 1px solid var(--border);
		border-radius: 14px 14px 0 0;
		box-shadow: var(--shadow);
		display: flex;
		flex-direction: column;
		overflow: hidden;
	}
	.grab {
		background: transparent;
		border: none;
		color: var(--text-2);
		padding: 4px;
	}
</style>
