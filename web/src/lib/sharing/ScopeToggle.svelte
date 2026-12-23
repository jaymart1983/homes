<!-- Compact segmented scope filter: All (blended) / Mine / Shared. -->
<script lang="ts">
	import type { ShareScope } from './api';

	let {
		value,
		onchange,
		label = 'Filter by owner'
	}: {
		value: ShareScope;
		onchange: (next: ShareScope) => void;
		label?: string;
	} = $props();

	const OPTIONS: { id: ShareScope; text: string }[] = [
		{ id: 'all', text: 'All' },
		{ id: 'mine', text: 'Mine' },
		{ id: 'shared', text: 'Shared' }
	];
</script>

<div class="scope-seg" role="group" aria-label={label}>
	{#each OPTIONS as opt (opt.id)}
		<button
			type="button"
			class="seg-btn"
			class:active={value === opt.id}
			aria-pressed={value === opt.id}
			onclick={() => onchange(opt.id)}
		>
			{opt.text}
		</button>
	{/each}
</div>

<style>
	.scope-seg {
		display: inline-flex;
		border: 1px solid var(--border);
		border-radius: 999px;
		overflow: hidden;
		background: var(--surface, var(--bg));
	}
	.seg-btn {
		border: none;
		border-radius: 0;
		background: transparent;
		color: var(--muted);
		font-size: 0.78rem;
		font-weight: 600;
		padding: 4px 10px;
		min-height: 28px;
		cursor: pointer;
	}
	.seg-btn + .seg-btn {
		border-left: 1px solid var(--border);
	}
	.seg-btn.active {
		background: var(--accent);
		color: #fff;
	}
</style>
