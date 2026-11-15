<!--
	Admin page: the tabs Settings, Data, Jobs and Profile. Each tab is its own route, so a link can open one tab.
	The old paths /more, /settings, /settings/ai, /data and /jobs redirect to these tabs.
-->
<script lang="ts">
	import type { Snippet } from 'svelte';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';

	let { children }: { children: Snippet } = $props();

	const tabs = [
		{ href: '/admin/settings' as const, label: 'Settings' },
		{ href: '/admin/data' as const, label: 'Data' },
		{ href: '/admin/jobs' as const, label: 'Jobs' },
		{ href: '/admin/profile' as const, label: 'Profile' }
	];

	function active(href: string): boolean {
		const path = page.url.pathname.replace(/\/$/, '');
		return path === href || path.startsWith(href + '/');
	}
</script>

<div class="admin-tabs-wrap">
	<nav class="admin-tabs" aria-label="Admin">
		{#each tabs as tab (tab.href)}
			<a href={resolve(tab.href)} class:active={active(tab.href)} aria-current={active(tab.href) ? 'page' : undefined}>{tab.label}</a>
		{/each}
	</nav>
</div>
<div class="admin-body">{@render children()}</div>

<style>
	.admin-tabs-wrap {
		position: sticky;
		top: 0;
		z-index: 10;
		padding: var(--safe-top) 16px 0;
		background: var(--bg);
	}
	.admin-tabs {
		display: flex;
		gap: 4px;
		overflow-x: auto;
		border-bottom: 1px solid var(--border);
		max-width: 760px;
		margin: 0 auto;
	}
	.admin-tabs a {
		flex: 1 0 auto;
		display: inline-flex;
		align-items: center;
		justify-content: center;
		min-height: var(--touch);
		padding: 0 12px;
		color: var(--text-2);
		text-decoration: none;
		white-space: nowrap;
		border-bottom: 3px solid transparent;
	}
	.admin-tabs a.active {
		color: var(--text);
		font-weight: 600;
		border-bottom-color: var(--accent);
	}
	/* The tab row holds the top safe area. The tab pages add no second one. */
	.admin-body {
		--safe-top: 0px;
	}
</style>
