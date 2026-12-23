<!--
	A whole-number field with thousands separators (owner, 2026-11-18): "700000" shows as "700,000" while the
	person types. The caret stays after the same digit. onchange gets the number, or null for an empty field.
-->
<script lang="ts">
	import { groupDigits, parseGrouped, regroup } from './grouped';

	interface Props {
		id: string;
		value: number | null;
		onchange: (value: number | null) => void;
		placeholder?: string;
	}
	let { id, value, onchange, placeholder = '' }: Props = $props();

	let shown = $derived(value === null ? '' : groupDigits(String(Math.round(value))));

	function oninput(e: Event & { currentTarget: HTMLInputElement }): void {
		const el = e.currentTarget;
		const next = regroup(el.value, el.selectionStart ?? el.value.length);
		el.value = next.text;
		el.setSelectionRange(next.caret, next.caret);
	}
</script>

<input
	{id}
	type="text"
	inputmode="numeric"
	autocomplete="off"
	{placeholder}
	value={shown}
	{oninput}
	onchange={(e) => onchange(parseGrouped(e.currentTarget.value))}
/>
