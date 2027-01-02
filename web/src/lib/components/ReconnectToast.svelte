<!--
	One small global toast while the server restarts (owner, 2026-11-18). lib/api.ts sets the reconnect state.
	- retrying: "Scout is updating, reconnecting…". The calls try again by themselves.
	- failed: a call stopped after the retry window. "Retry" loads the page again.
	- ok: no toast. Each answer of the app hides it.
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { onReconnect, RECONNECT_TEXT, type ReconnectState } from '../api';

	let phase = $state<ReconnectState>('ok');
	onMount(() => onReconnect((s) => (phase = s)));
</script>

{#if phase !== 'ok'}
	<div class="toast" role="status" aria-live="polite" data-testid="reconnect-toast" data-state={phase}>
		{#if phase === 'retrying'}
			<span class="spin" aria-hidden="true"></span>
			<span>{RECONNECT_TEXT}</span>
		{:else}
			<span>Couldn't reach Homes</span>
			<button type="button" onclick={() => location.reload()}>Retry</button>
		{/if}
	</div>
{/if}

<style>
	.toast {
		position: fixed;
		z-index: 1000;
		left: 50%;
		bottom: calc(16px + var(--safe-bottom, 0px));
		transform: translateX(-50%);
		display: flex;
		align-items: center;
		gap: 8px;
		max-width: calc(100vw - 32px);
		padding: 6px 12px;
		border-radius: 999px;
		background: var(--surface-bg, var(--surface));
		border: var(--card-border, 1px solid var(--border-subtle));
		box-shadow: var(--shadow-float, var(--shadow));
		backdrop-filter: blur(var(--surface-blur, 0px));
		-webkit-backdrop-filter: blur(var(--surface-blur, 0px));
		font-size: 0.85rem;
		white-space: nowrap;
	}
	button {
		min-height: 0;
		padding: 2px 10px;
		font-size: 0.85rem;
	}
	.spin {
		width: 12px;
		height: 12px;
		border-radius: 50%;
		border: 2px solid var(--border);
		border-top-color: var(--accent);
		animation: spin 0.9s linear infinite;
	}
	@keyframes spin {
		to {
			transform: rotate(360deg);
		}
	}
	@media (prefers-reduced-motion: reduce) {
		.spin {
			animation: none;
		}
	}
</style>
