<!-- A small modal dialog (the native dialog element). Escape or the backdrop closes it. -->
<script lang="ts">
	import { onMount, type Snippet } from 'svelte';

	interface Props {
		title: string;
		onclose: () => void;
		children: Snippet;
	}
	let { title, onclose, children }: Props = $props();
	let el = $state<HTMLDialogElement | null>(null);

	onMount(() => {
		el?.showModal();
	});

	function backdrop(e: MouseEvent) {
		if (e.target === el) el?.close();
	}
</script>

<dialog bind:this={el} aria-label={title} {onclose} onclick={backdrop}>
	<div class="body">
		<h3>{title}</h3>
		{@render children()}
	</div>
</dialog>

<style>
	dialog {
		width: min(420px, calc(100vw - 32px));
		max-height: calc(100vh - 32px);
		padding: 0;
		border: var(--card-border, 1px solid var(--border-subtle));
		border-radius: var(--r-lg, var(--radius));
		background: var(--surface-bg, var(--surface));
		color: var(--text);
		box-shadow: var(--shadow-float, var(--shadow));
		backdrop-filter: blur(var(--surface-blur, 0px));
		-webkit-backdrop-filter: blur(var(--surface-blur, 0px));
	}
	dialog::backdrop {
		background: rgba(0, 0, 0, 0.45);
	}
	.body {
		padding: 16px;
	}
	.body :global(.actions) {
		display: flex;
		flex-wrap: wrap;
		justify-content: flex-end;
		gap: 8px;
		margin-top: 16px;
	}
	.body :global(button.danger) {
		border-color: var(--danger);
		color: var(--danger);
	}
</style>
