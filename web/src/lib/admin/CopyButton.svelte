<!-- A copy icon button. It writes one value to the clipboard and shows a check mark for a moment. -->
<script lang="ts">
	let { value, label }: { value: string; label: string } = $props();
	let mark = $state<'idle' | 'done' | 'failed'>('idle');

	async function copy() {
		try {
			await navigator.clipboard.writeText(value);
			mark = 'done';
		} catch {
			// The browser refused the clipboard. The value stays on the page as text that the user can select.
			mark = 'failed';
		}
		setTimeout(() => (mark = 'idle'), 2000);
	}
</script>

<button
	type="button"
	class="copy"
	title={mark === 'done' ? 'Copied' : mark === 'failed' ? 'The browser refused the clipboard. Select the text and copy it.' : label}
	aria-label={label}
	data-state={mark}
	onclick={copy}
>
	<svg viewBox="0 0 24 24" aria-hidden="true">
		{#if mark === 'done'}
			<path d="M5 13l4 4L19 7" />
		{:else if mark === 'failed'}
			<path d="M6 6l12 12 M18 6L6 18" />
		{:else}
			<path d="M9 9h11v11H9z M5 15H4V4h11v1" />
		{/if}
	</svg>
	<span class="sr" aria-live="polite">{mark === 'done' ? 'Copied' : mark === 'failed' ? 'Not copied' : ''}</span>
</button>

<style>
	.copy {
		flex: none;
		width: var(--touch);
		padding: 0;
		display: inline-grid;
		place-items: center;
		color: var(--text-2);
	}
	.copy[data-state='done'] {
		color: var(--accent);
	}
	svg {
		width: 20px;
		height: 20px;
		fill: none;
		stroke: currentColor;
		stroke-width: 2;
		stroke-linecap: round;
		stroke-linejoin: round;
	}
	.sr {
		position: absolute;
		width: 1px;
		height: 1px;
		overflow: hidden;
		clip-path: inset(50%);
	}
</style>
