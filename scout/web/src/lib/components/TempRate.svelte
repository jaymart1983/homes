<!--
	A temporary or teaser rate (owner, 2026-11-18): the rate text with a dotted underline and a small "temp" tag.
	The explanation shows on hover (title), on keyboard focus and on a tap (a bubble below the text).
	A tap focuses the button and then clicks it, so the click only opens. A tap elsewhere (blur) or Escape closes.
-->
<script lang="ts">
	let { text, tip, tag = 'temp' }: { text: string; tip: string; tag?: string } = $props();
	let open = $state(false);
</script>

<span class="wrap"
	><button
		type="button"
		class="temp-rate"
		title={tip}
		aria-label={`${text}, ${tag}. ${tip}`}
		aria-expanded={open}
		data-testid="temp-rate"
		onclick={() => (open = true)}
		onfocus={() => (open = true)}
		onblur={() => (open = false)}
		onkeydown={(e) => e.key === 'Escape' && (open = false)}
		>{text}<span class="tag">{tag}</span></button
	>{#if open}<span class="bubble" role="tooltip" data-testid="temp-rate-tip">{tip}</span>{/if}</span
>

<style>
	.wrap {
		position: relative;
		display: inline;
	}
	.temp-rate {
		display: inline;
		min-height: 0;
		padding: 0;
		border: 0;
		border-radius: 0;
		background: none;
		font: inherit;
		color: inherit;
		text-decoration: underline dotted;
		text-underline-offset: 3px;
		cursor: help;
	}
	.tag {
		margin-left: 3px;
		padding: 0 4px;
		border-radius: 6px;
		background: var(--warn-bg);
		color: var(--warn-text);
		font-size: 0.68em;
		font-weight: 600;
		vertical-align: 1px;
	}
	.bubble {
		position: absolute;
		z-index: 40;
		left: 0;
		top: calc(100% + 4px);
		width: max-content;
		max-width: min(280px, 80vw);
		padding: 6px 8px;
		border: 1px solid var(--border);
		border-radius: 8px;
		background: var(--surface);
		box-shadow: var(--shadow);
		color: var(--text);
		font-size: 0.8rem;
		font-weight: 400;
		line-height: 1.3;
		white-space: normal;
		text-align: left;
	}
</style>
