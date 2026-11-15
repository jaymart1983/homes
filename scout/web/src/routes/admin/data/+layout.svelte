<!--
	Data tab of the Admin page (PLAN.md section 9.2): explorer, review list, recent changes and insurance quotes (PC-8).
	Each tab is its own route, so a link can open one tab.
-->
<script lang="ts">
	import type { Snippet } from 'svelte';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';

	let { children }: { children: Snippet } = $props();

	const tabs = [
		{ href: '/admin/data' as const, label: 'Explorer' },
		{ href: '/admin/data/review' as const, label: 'Review list' },
		{ href: '/admin/data/changes' as const, label: 'Recent changes' },
		{ href: '/admin/data/quotes' as const, label: 'Quotes' }
	];

	function active(href: string): boolean {
		const path = page.url.pathname.replace(/\/$/, '');
		return path === href;
	}
</script>

<div class="data-tabs-wrap">
	<nav class="data-tabs" aria-label="Data">
		{#each tabs as tab (tab.href)}
			<a href={resolve(tab.href)} class:active={active(tab.href)} aria-current={active(tab.href) ? 'page' : undefined}
				>{tab.label}</a
			>
		{/each}
	</nav>
</div>
{@render children()}

<style>
	.data-tabs-wrap {
		padding: 8px 16px 0;
	}
	.data-tabs {
		display: flex;
		gap: 4px;
		overflow-x: auto;
		border-bottom: 1px solid var(--border);
		max-width: 100%;
	}
	.data-tabs a {
		display: inline-flex;
		align-items: center;
		min-height: var(--touch);
		padding: 0 12px;
		color: var(--text-2);
		text-decoration: none;
		white-space: nowrap;
		border-bottom: 3px solid transparent;
	}
	.data-tabs a.active {
		color: var(--text);
		font-weight: 600;
		border-bottom-color: var(--accent);
	}
</style>
