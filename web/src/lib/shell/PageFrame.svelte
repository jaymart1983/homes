<!--
	The frame of each page that is not the map (AIR-PLAN S2): a title bar with Cancel and OK, and the page below it.
	Cancel and OK both go back to the map. OK first awaits onok. When onok throws, the page stays and shows the error.
-->
<script lang="ts">
	import type { Snippet } from 'svelte';
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { errorText } from '../api';

	interface Props {
		title: string;
		onok?: (() => void | Promise<void>) | null;
		children: Snippet;
	}
	let { title, onok = null, children }: Props = $props();

	let busy = $state(false);
	let error = $state('');

	function toMap() {
		void goto(resolve('/'));
	}

	async function ok() {
		if (busy) return;
		error = '';
		busy = true;
		try {
			if (onok) await onok();
			toMap();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}
</script>

<div class="frame" data-testid="page-frame">
	<header class="bar">
		<button type="button" class="cancel" onclick={toMap} data-testid="frame-cancel">Cancel</button>
		<span class="title" data-testid="frame-title">{title}</span>
		<button type="button" class="primary ok" onclick={ok} disabled={busy} data-testid="frame-ok">OK</button>
	</header>
	{#if error}<p class="error frame-error" role="alert">{error}</p>{/if}
	<div class="body">{@render children()}</div>
</div>

<style>
	.frame {
		position: fixed;
		inset: 0;
		display: flex;
		flex-direction: column;
		background-color: color-mix(in oklab, var(--accent) var(--canvas-mix, 0%), var(--bg));
		background-image: var(--bg-image, none);
		background-attachment: fixed;
	}
	.bar {
		flex: none;
		display: grid;
		grid-template-columns: auto minmax(0, 1fr) auto;
		align-items: center;
		gap: 8px;
		padding: calc(6px + var(--safe-top)) calc(8px + var(--safe-right)) 6px calc(8px + var(--safe-left));
		background: var(--surface-bg, var(--surface));
		border-bottom: var(--card-border, 1px solid var(--border-subtle));
		backdrop-filter: blur(var(--surface-blur, 0px));
		-webkit-backdrop-filter: blur(var(--surface-blur, 0px));
		transition:
			margin var(--dur-base, 180ms) var(--ease-out, ease-out),
			border-radius var(--dur-base, 180ms) var(--ease-out, ease-out),
			box-shadow var(--dur-base, 180ms) var(--ease-out, ease-out);
	}
	/* Movable navigation chrome layouts (platform/v0.15.0 data-chrome) */
	:global(html[data-chrome='floating-pill']) .bar {
		width: min(760px, calc(100% - 24px - var(--safe-left) - var(--safe-right)));
		margin: calc(10px + var(--safe-top)) auto 4px;
		padding: 6px 12px;
		border: var(--card-border, 1px solid var(--border-subtle));
		border-radius: var(--r-pill, 999px);
		box-shadow: var(--shadow-float, var(--shadow));
	}
	:global(html[data-chrome='minimal']) .bar {
		padding: calc(3px + var(--safe-top)) calc(12px + var(--safe-right)) 3px calc(12px + var(--safe-left));
		background: color-mix(in oklab, var(--surface-bg, var(--surface)) 78%, transparent);
		border-bottom: 1px solid color-mix(in oklab, var(--border-subtle) 45%, transparent);
		box-shadow: none;
	}
	:global(html[data-chrome='minimal']) .bar button {
		min-height: 34px;
		padding: 0 12px;
		font-size: var(--text-sm, 0.875rem);
	}
	:global(html[data-chrome='minimal']) .title {
		font-size: var(--text-base, 1rem);
	}
	@media (min-width: 821px) {
		:global(html[data-chrome='left-rail']) .frame {
			flex-direction: row;
		}
		:global(html[data-chrome='left-rail']) .bar {
			width: 220px;
			display: flex;
			flex-direction: column;
			align-items: stretch;
			justify-content: flex-start;
			gap: 10px;
			padding: calc(16px + var(--safe-top)) 14px calc(16px + var(--safe-bottom));
			border-bottom: 0;
			border-right: var(--card-border, 1px solid var(--border-subtle));
		}
		:global(html[data-chrome='left-rail']) .title {
			order: -1;
			text-align: left;
			padding-bottom: 10px;
			border-bottom: 1px solid var(--border-subtle);
		}
		:global(html[data-chrome='left-rail']) .ok {
			order: 1;
		}
		:global(html[data-chrome='left-rail']) .cancel {
			order: 2;
		}
		:global(html[data-chrome='left-rail']) .body {
			--safe-top: env(safe-area-inset-top, 0px);
		}
	}
	.title {
		font-size: 1.05rem;
		font-weight: 600;
		text-align: center;
		white-space: nowrap;
		overflow: hidden;
		text-overflow: ellipsis;
	}
	.cancel {
		background: transparent;
	}
	.frame-error {
		margin: 8px 16px 0;
	}
	/* The page scrolls below the bar. The bar holds the top safe area, so the page adds no second one. */
	.body {
		--safe-top: 0px;
		flex: 1;
		min-height: 0;
		overflow-x: hidden;
		overflow-y: auto;
		-webkit-overflow-scrolling: touch;
		padding-bottom: var(--safe-bottom);
	}
</style>
