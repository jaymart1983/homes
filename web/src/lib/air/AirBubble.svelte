<!--
	AiR on the map (owner, 2026-11-18): a small mascot bubble in the lower left corner. It replaces the AiR column.
	A click on the bubble opens the chat panel above it. The thread stays mounted while the panel is closed,
	so a reply still streams in. The mascot thinks while AiR works. A reply that lands while the panel is closed
	gives the unread dot. The panel closes when a File opens and on a click on an empty part of the map.
-->
<script lang="ts">
	import { onMount, untrack } from 'svelte';
	import { filesStore } from '../files/files.svelte';
	import AirThread from './AirThread.svelte';
	import { airBubble } from './bubble.svelte';
	import Mascot from './Mascot.svelte';
	import { AIR_W, airWidth } from '../shell/layout';
	import ResizeEdge from '../shell/ResizeEdge.svelte';
	import { widths } from '../shell/widths.svelte';

	let winW = $state(1280);
	let panelW = $derived(airWidth(winW, widths.air));

	const KEY = 'scout.airOpen';

	onMount(() => {
		try {
			if (localStorage.getItem(KEY) === '1' && !filesStore.shown) airBubble.set(true);
		} catch {
			// The panel starts closed.
		}
		return () => airBubble.set(false);
	});

	// AiR folds to its bubble when a File window opens.
	$effect(() => {
		if (filesStore.shown) untrack(() => airBubble.set(false));
	});

	function toggle(): void {
		airBubble.toggle();
		try {
			localStorage.setItem(KEY, airBubble.open ? '1' : '0');
		} catch {
			// The choice applies to this page view only.
		}
	}
</script>

{#snippet lead()}
	<span class="who" aria-hidden="true"><Mascot kind="air" thinking={airBubble.state.busy} size={26} /></span>
{/snippet}
{#snippet tail()}
	<button type="button" class="fold" data-testid="air-close" aria-label="Close AiR" title="Close" onclick={toggle}>
		<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M4 6l4 4 4-4" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" /></svg>
	</button>
{/snippet}

<svelte:window bind:innerWidth={winW} />

<div class="air" data-testid="air-bubble" data-open={airBubble.open}>
	<div class="panel" class:open={airBubble.open} inert={!airBubble.open} data-testid="air-panel" style:--air-w={`${panelW}px`}>
		<AirThread onstate={(s) => airBubble.update(s)} {lead} {tail} />
		<ResizeEdge edge="right" width={panelW} min={AIR_W} max={airWidth(winW, 99999)} onwidth={(px) => widths.set('air', px)} label="Resize AiR" />
	</div>
	<button
		type="button"
		class="bubble"
		data-testid="air-bubble-button"
		data-busy={airBubble.state.busy}
		aria-expanded={airBubble.open}
		aria-label={airBubble.unread ? 'Open AiR, new reply' : airBubble.open ? 'Close AiR' : 'Open AiR'}
		title="AiR"
		onclick={toggle}
	>
		<Mascot kind="air" thinking={airBubble.state.busy} unread={airBubble.unread} size={60} />
	</button>
</div>

<style>
	.air {
		display: contents;
	}
	.bubble {
		position: absolute;
		z-index: 12;
		left: calc(10px + var(--safe-left));
		bottom: calc(12px + var(--safe-bottom) + var(--drive-h, 0px));
		width: 64px;
		height: 64px;
		min-height: 0;
		padding: 2px;
		border: none;
		border-radius: 50%;
		background: transparent;
		box-shadow: none;
		filter: drop-shadow(0 3px 6px rgba(0, 0, 0, 0.25));
		transition: transform 0.2s ease;
	}
	.bubble:hover {
		transform: scale(1.06);
	}
	.bubble:focus-visible {
		outline: 3px solid var(--accent);
		outline-offset: 2px;
	}
	.bubble[aria-expanded='true'] {
		transform: scale(0.92);
	}
	.panel {
		position: absolute;
		z-index: 12;
		left: calc(10px + var(--safe-left));
		bottom: calc(84px + var(--safe-bottom) + var(--drive-h, 0px));
		width: min(var(--air-w, 380px), calc(100% - 20px));
		height: min(620px, calc(100% - 170px - var(--safe-top) - var(--safe-bottom)));
		display: flex;
		border-radius: 16px;
		overflow: hidden;
		box-shadow: var(--shadow-float, 0 8px 30px rgba(0, 0, 0, 0.22));
		border: var(--card-border, 1px solid var(--border-subtle));
		background: var(--surface-bg, var(--surface));
		backdrop-filter: blur(var(--surface-blur, 0px));
		-webkit-backdrop-filter: blur(var(--surface-blur, 0px));
		transform-origin: 30px calc(100% + 40px);
		transform: scale(0.2);
		opacity: 0;
		visibility: hidden;
		transition:
			transform 0.32s cubic-bezier(0.3, 0.7, 0.3, 1),
			opacity 0.2s ease,
			visibility 0s 0.32s;
	}
	.panel.open {
		transform: none;
		opacity: 1;
		visibility: visible;
		transition:
			transform 0.38s cubic-bezier(0.2, 0.9, 0.3, 1.1),
			opacity 0.2s ease,
			visibility 0s;
	}
	.who {
		display: grid;
		margin: -4px 0 -4px -6px;
	}
	.fold {
		width: 30px;
		height: 30px;
		min-height: 30px;
		padding: 0;
		display: grid;
		place-items: center;
		border: none;
		border-radius: 8px;
		background: transparent;
		color: var(--text-2);
	}
	.fold:hover {
		background: var(--surface-2);
		color: var(--text);
	}
	@media (max-width: 799px) {
		.panel {
			left: 8px;
			right: 8px;
			width: auto;
			height: min(70%, calc(100% - 200px));
		}
	}
	@media (prefers-reduced-motion: reduce) {
		.bubble,
		.panel,
		.panel.open {
			transition: none;
		}
	}
</style>
