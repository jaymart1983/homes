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
		background: var(--bg);
	}
	.bar {
		flex: none;
		display: grid;
		grid-template-columns: auto minmax(0, 1fr) auto;
		align-items: center;
		gap: 8px;
		padding: calc(6px + var(--safe-top)) calc(8px + var(--safe-right)) 6px calc(8px + var(--safe-left));
		background: var(--surface);
		border-bottom: 1px solid var(--border);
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
