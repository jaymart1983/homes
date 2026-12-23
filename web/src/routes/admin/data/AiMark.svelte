<!--
	"AI added" mark (proposal-data-first.md 3.7 step 7). It shows on a row that an AI client or Scout AI
	added or changed. The text is fixed. It holds no database value.
-->
<script lang="ts">
	let {
		kind = 'added',
		unreviewed = false,
		compact = false
	}: { kind?: 'added' | 'changed'; unreviewed?: boolean; compact?: boolean } = $props();

	let full = $derived(`${kind === 'added' ? 'AI added' : 'AI changed'}${unreviewed ? ' · unreviewed' : ''}`);
</script>

<span class="ai-mark" data-testid="ai-mark" title={compact ? full : unreviewed ? 'Nobody reviewed this row yet.' : undefined}
	>{compact ? (unreviewed ? 'AI new' : 'AI') : full}{#if compact}<span class="sr">{full}</span>{/if}</span
>

<style>
	.ai-mark {
		display: inline-block;
		padding: 1px 8px;
		border-radius: 999px;
		font-size: 0.75rem;
		font-weight: 600;
		line-height: 1.5;
		white-space: nowrap;
		background: var(--warn-bg);
		color: var(--warn-text);
		border: 1px solid currentColor;
	}
	.sr {
		position: absolute;
		width: 1px;
		height: 1px;
		overflow: hidden;
		clip: rect(0 0 0 0);
	}
</style>
