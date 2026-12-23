<!--
	The tabs Details and Research of a listing (AG-9). The listing panel and the photo overlay data column both show it.
-->
<script lang="ts">
	interface Props {
		tab: 'details' | 'research';
	}
	let { tab = $bindable() }: Props = $props();
	let root = $state<HTMLElement | null>(null);

	/** Scroll the tabs into view, so that a tab change from a button far away shows. */
	export function reveal(): void {
		root?.scrollIntoView({ block: 'nearest' });
	}
</script>

<div class="ptabs" role="tablist" aria-label="Listing" bind:this={root}>
	<button role="tab" aria-selected={tab === 'details'} class:on={tab === 'details'} onclick={() => (tab = 'details')}>Details</button>
	<button role="tab" aria-selected={tab === 'research'} class:on={tab === 'research'} data-testid="tab-research" onclick={() => (tab = 'research')}>Research</button>
</div>

<style>
	.ptabs {
		display: flex;
		gap: 4px;
		border-bottom: 1px solid var(--border);
		margin: 8px 0;
	}
	.ptabs button {
		border: none;
		background: none;
		border-radius: 0;
		border-bottom: 3px solid transparent;
		padding: 0 12px;
	}
	.ptabs button.on {
		border-bottom-color: var(--accent);
		color: var(--accent);
		font-weight: 600;
	}
</style>
