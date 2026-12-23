<!-- One small monotone icon of ./icons.ts, drawn with currentColor. -->
<script lang="ts">
	import { ICONS, type Icon, type IconName } from './icons';

	let { name, size = 18 }: { name: IconName; size?: number } = $props();
	let icon = $derived<Icon>(ICONS[name]);
</script>

<svg viewBox="0 0 24 24" width={size} height={size} aria-hidden="true" focusable="false">
	{#each icon.paths as d, i (i)}
		{#if icon.stroke}
			<path {d} fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" />
		{:else}
			<path {d} fill="currentColor" fill-rule={icon.evenodd ? 'evenodd' : 'nonzero'} />
		{/if}
	{/each}
</svg>
