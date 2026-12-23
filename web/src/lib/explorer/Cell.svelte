<!--
	One explorer grid cell (subsystem-listings.md P8, PLAN.md E-9).
	The cell shows the stored value as Svelte text only. It makes no link, no image and no preview.
	A portal page URL stays text. The server sends a portal image URL in a safe text form
	("hxxps" and "[.]"), so that no program can load it. The CSP blocks an image load as a second guard.
-->
<script lang="ts">
	import { cellText } from '../format';

	interface Props {
		value: unknown;
		max?: number;
	}

	let { value, max = 200 }: Props = $props();

	const SAFE_FORM_NOTE = 'Portal image URL in safe text form. The app never loads it.';

	let text = $derived(cellText(value));
	let shown = $derived(text.length > max ? text.slice(0, max) + '…' : text);
	let safeForm = $derived(/hxxps?:\/\//i.test(text));
	let title = $derived(safeForm ? `${SAFE_FORM_NOTE}\n${text}` : text.length > 60 ? text : undefined);
</script>

<td class:safe-form={safeForm} {title}>{shown}</td>

<style>
	td {
		border-bottom: 1px solid var(--border);
		padding: 4px 8px;
		text-align: left;
		white-space: nowrap;
		max-width: 320px;
		overflow: hidden;
		text-overflow: ellipsis;
		vertical-align: top;
	}
	.safe-form {
		font-style: italic;
		color: var(--text-2);
	}
</style>
