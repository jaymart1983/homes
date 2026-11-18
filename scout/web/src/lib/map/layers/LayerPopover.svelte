<!--
	Filter popover of one layer pill (AIR-PLAN section 4, "S5 Map"). Each popover has "Hide layer".
	The page shows one popover at a time, under the pill bar.
-->
<script lang="ts">
	import type { Snippet } from 'svelte';
	import { dismiss } from '../../components/dismiss';

	interface Props {
		title: string;
		/** The layer key, for the tests. */
		key: string;
		onhide: () => void;
		onclose: () => void;
		children?: Snippet;
	}
	let { title, key, onhide, onclose, children }: Props = $props();
</script>

<section class="pop" aria-label={`${title} filters`} data-testid="layer-popover" data-layer={key} use:dismiss={{ onclose, ignore: '[data-testid="pill-bar"]' }}>
	<header>
		<h2>{title}</h2>
		<button class="close" onclick={onclose} aria-label="Close">×</button>
	</header>
	{#if children}<div class="body">{@render children()}</div>{/if}
	<footer>
		<button class="hide" onclick={onhide} data-testid="hide-layer">Hide layer</button>
	</footer>
</section>

<style>
	.pop {
		background: var(--surface);
		box-shadow: var(--shadow);
		border-radius: var(--radius);
		padding: 8px 12px 12px;
		width: min(340px, 100%);
		max-height: 60vh;
		overflow-y: auto;
	}
	header {
		display: flex;
		align-items: center;
		justify-content: space-between;
	}
	h2 {
		margin: 0;
		font-size: 1rem;
	}
	.close {
		width: var(--touch);
		padding: 0;
		border: none;
		background: none;
		font-size: 1.5rem;
	}
	.body {
		margin-top: 4px;
	}
	footer {
		margin-top: 10px;
		display: flex;
		justify-content: flex-end;
	}
	.hide {
		color: var(--danger);
	}
</style>
