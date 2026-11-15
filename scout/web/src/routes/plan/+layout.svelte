<!--
	Plan destination (PLAN.md section 9.2): tabs Notes (Scouting plan), Journal, Profile and Threads.
	Each tab is its own route, so a link can open one tab. JRN-02 builds Journal and Profile. CH-8 builds Threads.
-->
<script lang="ts">
	import type { Snippet } from 'svelte';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';

	let { children }: { children: Snippet } = $props();

	const tabs = [
		{ href: '/plan' as const, label: 'Notes' },
		{ href: '/plan/journal' as const, label: 'Journal' },
		{ href: '/plan/profile' as const, label: 'Profile' },
		{ href: '/plan/threads' as const, label: 'Threads' }
	];

	function active(href: string): boolean {
		const path = page.url.pathname.replace(/\/$/, '');
		// CH-8: a thread page (/plan/threads/<id>) belongs to the Threads tab.
		return path === href || (href === '/plan/threads' && path.startsWith(href + '/'));
	}
</script>

<div class="plan-tabs-wrap">
	<nav class="plan-tabs" aria-label="Plan">
		{#each tabs as tab (tab.href)}
			<a href={resolve(tab.href)} class:active={active(tab.href)} aria-current={active(tab.href) ? 'page' : undefined}>{tab.label}</a>
		{/each}
	</nav>
</div>
{@render children()}

<style>
	.plan-tabs-wrap {
		padding: calc(8px + var(--safe-top)) 16px 0;
		max-width: 760px;
		margin: 0 auto;
	}
	.plan-tabs {
		display: flex;
		gap: 4px;
		overflow-x: auto;
		border-bottom: 1px solid var(--border);
		max-width: 100%;
	}
	.plan-tabs a {
		display: inline-flex;
		align-items: center;
		min-height: var(--touch);
		padding: 0 12px;
		color: var(--text-2);
		text-decoration: none;
		white-space: nowrap;
		border-bottom: 3px solid transparent;
	}
	.plan-tabs a.active {
		color: var(--text);
		font-weight: 600;
		border-bottom-color: var(--accent);
	}
</style>
