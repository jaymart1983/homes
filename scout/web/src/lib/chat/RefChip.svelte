<!-- One record chip. A tap opens the record on the map. The name is data and shows as text. -->
<script lang="ts">
	import { chipHref, type EntityKind } from './links';

	interface Props {
		type: EntityKind;
		id: number;
		name: string | null;
		slug?: string | null;
	}
	let { type, id, name, slug = null }: Props = $props();

	let href = $derived(chipHref(type, id, slug));
	let label = $derived(name ?? `${type} ${id}`);
</script>

{#if href}
	<!-- An app-internal link with a query. resolve() takes no query, so the rule does not apply. -->
	<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
	<a class="chip" {href} data-testid="chip" data-chip={`${type}:${id}`}><span class="kind">{type}</span>{label}</a>
{:else}
	<span class="chip" data-testid="chip" data-chip={`${type}:${id}`}><span class="kind">{type}</span>{label}</span>
{/if}

<style>
	.chip {
		display: inline-flex;
		align-items: baseline;
		gap: 6px;
		max-width: 100%;
		font-size: 0.85rem;
		line-height: 1.3;
		background: var(--surface-2);
		border: 1px solid var(--border);
		border-radius: 999px;
		padding: 3px 10px;
		color: var(--text);
		text-decoration: none;
		overflow-wrap: anywhere;
		vertical-align: baseline;
	}
	a.chip {
		border-color: var(--accent);
	}
	.kind {
		font-size: 0.7rem;
		text-transform: uppercase;
		letter-spacing: 0.04em;
		color: var(--text-2);
	}
</style>
