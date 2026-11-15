<!-- The five destinations (PLAN.md section 9.2): bottom bar on a phone, left rail on a desktop. -->
<script lang="ts">
	import { resolve } from '$app/paths';
	import { page } from '$app/state';

	const items = [
		{ href: '/' as const, label: 'Map', icon: 'M12 2 4 6v16l8-4 8 4V6z M12 2v16' },
		{ href: '/plan' as const, label: 'Plan', icon: 'M6 3h12v18H6z M9 8h6 M9 12h6 M9 16h4' },
		{ href: '/mail' as const, label: 'Mail', icon: 'M3 6h18v12H3z M3 6l9 7 9-7' },
		{ href: '/feed' as const, label: 'Feed', icon: 'M5 5h14 M5 12h14 M5 19h9' },
		{ href: '/more' as const, label: 'More', icon: 'M5 12h.01 M12 12h.01 M19 12h.01' }
	];
	const moreRoutes = ['/more', '/data', '/settings'];

	function active(href: string): boolean {
		const path = page.url.pathname;
		if (href === '/') return path === '/';
		if (href === '/more') return moreRoutes.some((r) => path === r || path.startsWith(r + '/'));
		return path === href || path.startsWith(href + '/');
	}
</script>

<nav aria-label="Main">
	{#each items as item (item.href)}
		<a href={resolve(item.href)} class:active={active(item.href)} aria-current={active(item.href) ? 'page' : undefined}>
			<svg viewBox="0 0 24 24" aria-hidden="true"><path d={item.icon} /></svg>
			<span>{item.label}</span>
		</a>
	{/each}
</nav>

<style>
	nav {
		position: fixed;
		z-index: 20;
		display: flex;
		background: var(--surface);
		border-color: var(--border);
		border-style: solid;
		border-width: 0;
	}
	a {
		flex: 1;
		display: flex;
		flex-direction: column;
		align-items: center;
		justify-content: center;
		gap: 2px;
		min-height: var(--touch);
		min-width: var(--touch);
		color: var(--text-2);
		text-decoration: none;
		font-size: 0.75rem;
	}
	a.active {
		color: var(--accent);
		font-weight: 600;
	}
	svg {
		width: 24px;
		height: 24px;
		fill: none;
		stroke: currentColor;
		stroke-width: 2;
		stroke-linecap: round;
		stroke-linejoin: round;
	}
	@media (max-width: 799px) {
		nav {
			left: 0;
			right: 0;
			bottom: 0;
			height: calc(var(--nav-h) + var(--safe-bottom));
			padding: 0 var(--safe-right) var(--safe-bottom) var(--safe-left);
			border-top-width: 1px;
		}
	}
	@media (min-width: 800px) {
		nav {
			top: 0;
			bottom: 0;
			left: 0;
			width: calc(var(--rail-w) + var(--safe-left));
			flex-direction: column;
			justify-content: flex-start;
			padding: calc(12px + var(--safe-top)) 0 0 var(--safe-left);
			border-right-width: 1px;
		}
		a {
			flex: 0 0 72px;
		}
	}
</style>
