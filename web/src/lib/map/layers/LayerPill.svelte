<!--
	One pill of the map pill bar (AIR-PLAN section 4, "S5 Map"). Layers adds a pill for each layer that is on.
	A click on the pill opens the filters of that layer. A pill with changed filters shows the count of changes.
-->
<script lang="ts">
	interface Props {
		/** "listings", "campgrounds", "events", "cat:<key>", "clusters", "heat" or "opt:<key>". */
		key: string;
		label: string;
		count?: number | null;
		color?: string;
		/** Count of changed filters of the layer. 0 shows no badge. */
		changed?: number;
		open: boolean;
		title?: string;
		onclick: () => void;
	}
	let { key, label, count = null, color, changed = 0, open, title, onclick }: Props = $props();

	const num = new Intl.NumberFormat('en-US');

	let text = $derived(`${label}${count !== null ? ` (${num.format(count)})` : ''}`);
</script>

<!-- The badge number and the caret are CSS content, so the text of the pill is the label and the count only. -->
<button
	class="pill"
	class:open
	aria-expanded={open}
	aria-haspopup="dialog"
	aria-label={changed > 0 ? `${text}, ${changed} filters changed` : text}
	data-pill={key}
	data-changed={changed}
	{title}
	{onclick}
>
	{#if color}<span class="dot" style:background={color} aria-hidden="true"></span>{/if}
	<span class="text">{text}</span>
	{#if changed > 0}<span class="badge" data-n={changed} aria-hidden="true"></span>{/if}
	<span class="caret" aria-hidden="true"></span>
</button>

<style>
	.pill {
		display: inline-flex;
		align-items: center;
		gap: 6px;
		flex: none;
		border-radius: 999px;
		padding: 0 12px;
		font-size: 0.9rem;
		box-shadow: var(--shadow);
		white-space: nowrap;
		border-color: var(--accent);
		color: var(--accent);
		font-weight: 600;
	}
	.pill.open {
		background: var(--accent);
		color: var(--accent-text);
	}
	.dot {
		width: 10px;
		height: 10px;
		border-radius: 50%;
		flex: none;
	}
	.badge {
		min-width: 18px;
		height: 18px;
		padding: 0 5px;
		border-radius: 9px;
		background: var(--accent);
		color: var(--accent-text);
		font-size: 0.75rem;
		line-height: 18px;
		text-align: center;
	}
	.badge::after {
		content: attr(data-n);
	}
	.caret::after {
		content: '▾';
	}
	.pill.open .badge {
		background: var(--accent-text);
		color: var(--accent);
	}
	.caret {
		font-size: 0.7rem;
		font-weight: 400;
	}
</style>
