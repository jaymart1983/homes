<!-- One record reference in text: a plain inline link. A tap opens the record on the map. The name is data and shows as text.
	onopen: an optional handler. When it returns true, the link does not navigate. -->
<script lang="ts">
	import { chipHref, type EntityKind } from './links';

	interface Props {
		type: EntityKind;
		id: number;
		name: string | null;
		slug?: string | null;
		onopen?: (type: EntityKind, id: number) => boolean;
	}
	let { type, id, name, slug = null, onopen }: Props = $props();

	let href = $derived(chipHref(type, id, slug));
	let label = $derived(name ?? `${type} ${id}`);

	function click(e: MouseEvent): void {
		if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
		if (onopen?.(type, id)) e.preventDefault();
	}
</script>

{#if href}
	<!-- An app-internal link with a query. resolve() takes no query, so the rule does not apply. -->
	<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
	<a class="ref" {href} onclick={click} data-testid="chip" data-chip={`${type}:${id}`}>{label}</a>
{:else}
	<span class="ref plain" data-testid="chip" data-chip={`${type}:${id}`}>{label}</span>
{/if}

<style>
	.ref {
		color: var(--accent);
		font-weight: 550;
		text-decoration: none;
		/* An address never breaks inside a word. It wraps between words only. */
		overflow-wrap: normal;
		word-break: normal;
		hyphens: none;
		cursor: pointer;
	}
	.ref:hover,
	.ref:focus-visible {
		text-decoration: underline;
		text-decoration-color: color-mix(in srgb, var(--accent) 45%, transparent);
		text-underline-offset: 2px;
	}
	.ref.plain {
		color: inherit;
		cursor: default;
	}
</style>
