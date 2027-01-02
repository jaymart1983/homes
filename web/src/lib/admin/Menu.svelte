<!-- A small menu: one button and a list of actions. A click outside or Escape closes it. -->
<script lang="ts">
	import type { Snippet } from 'svelte';

	export interface MenuItem {
		label: string;
		danger?: boolean;
		run: () => void;
	}

	interface Props {
		label: string;
		items: MenuItem[];
		/** Open the list above the button. */
		up?: boolean;
		/** Align the list with the left or the right side of the button. */
		align?: 'left' | 'right';
		buttonClass?: string;
		children: Snippet;
	}
	let { label, items, up = false, align = 'right', buttonClass = '', children }: Props = $props();
	let open = $state(false);
	let root = $state<HTMLElement | null>(null);
	let flip = $state(false);

	function toggle() {
		if (!open && root) {
			// Open the list above the button when the space below is too small (phone bottom bar included).
			const need = items.length * 44 + 80;
			flip = window.innerHeight - root.getBoundingClientRect().bottom < need;
		}
		open = !open;
	}

	function outside(e: Event) {
		if (open && root && e.target instanceof Node && !root.contains(e.target)) open = false;
	}

	function pick(item: MenuItem) {
		open = false;
		item.run();
	}
</script>

<svelte:window onclick={outside} onkeydown={(e) => e.key === 'Escape' && (open = false)} />

<span class="menu" bind:this={root}>
	<button type="button" class={buttonClass} title={label} aria-label={label} aria-haspopup="menu" aria-expanded={open} onclick={toggle}>
		{@render children()}
	</button>
	{#if open}
		<div class="list" class:up={up || flip} class:left={align === 'left'} role="menu" aria-label={label}>
			{#each items as item (item.label)}
				<button type="button" role="menuitem" class:danger={item.danger} onclick={() => pick(item)}>{item.label}</button>
			{/each}
		</div>
	{/if}
</span>

<style>
	.menu {
		position: relative;
		display: inline-flex;
	}
	.list {
		position: absolute;
		z-index: 30;
		top: calc(100% + 4px);
		right: 0;
		min-width: 170px;
		display: flex;
		flex-direction: column;
		padding: 4px;
		border: var(--card-border, 1px solid var(--border-subtle));
		border-radius: var(--r-lg, var(--radius));
		background: var(--surface-bg, var(--surface));
		box-shadow: var(--shadow-float, var(--shadow));
		backdrop-filter: blur(var(--surface-blur, 0px));
		-webkit-backdrop-filter: blur(var(--surface-blur, 0px));
	}
	.list.left {
		right: auto;
		left: 0;
	}
	.list.up {
		top: auto;
		bottom: calc(100% + 4px);
	}
	.list button {
		border: 0;
		border-radius: 6px;
		text-align: left;
		white-space: nowrap;
		background: transparent;
		color: var(--text);
		font-size: 1rem;
		font-weight: 400;
	}
	.list button:hover,
	.list button:focus-visible {
		background: var(--surface-2);
	}
	.list button.danger {
		color: var(--danger);
	}
</style>
