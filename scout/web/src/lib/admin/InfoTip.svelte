<!-- A small info icon. The help text is the tooltip. A tap or a click also shows the text below the icon. -->
<script lang="ts">
	let { text }: { text: string } = $props();
	let open = $state(false);
</script>

<span class="wrap">
	<button
		type="button"
		class="tip"
		title={text}
		aria-label="Help"
		aria-expanded={open}
		onclick={() => (open = !open)}
		onblur={() => (open = false)}
		onkeydown={(e) => e.key === 'Escape' && (open = false)}>i</button
	>
	{#if open}<span class="bubble" role="status">{text}</span>{/if}
</span>

<style>
	.wrap {
		position: relative;
		display: inline-flex;
		vertical-align: middle;
	}
	.tip {
		min-height: 0;
		width: 22px;
		height: 22px;
		padding: 0;
		border-radius: 50%;
		font-size: 0.8rem;
		font-style: italic;
		font-weight: 700;
		font-family: Georgia, serif;
		color: var(--text-2);
		line-height: 1;
	}
	.bubble {
		position: absolute;
		z-index: 15;
		top: 28px;
		left: -8px;
		width: min(260px, 70vw);
		padding: 8px 10px;
		border: 1px solid var(--border);
		border-radius: var(--radius);
		background: var(--surface);
		color: var(--text);
		box-shadow: var(--shadow);
		font-size: 0.85rem;
		font-weight: 400;
		line-height: 1.35;
	}
</style>
