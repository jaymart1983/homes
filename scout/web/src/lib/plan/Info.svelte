<!-- A small info mark. The explanation is in the tooltip, so the page text stays short (CLAUDE.md section 8). -->
<script lang="ts">
	let { text }: { text: string } = $props();
</script>

<button type="button" class="info" title={text} aria-label={text}>i</button>

<style>
	.info {
		display: inline-grid;
		place-items: center;
		width: 22px;
		height: 22px;
		min-height: 0;
		padding: 0;
		border: 1px solid var(--border);
		border-radius: 50%;
		background: none;
		font-size: 0.75rem;
		font-weight: 600;
		font-style: italic;
		color: var(--text-2);
		cursor: help;
		flex: 0 0 auto;
	}
</style>
