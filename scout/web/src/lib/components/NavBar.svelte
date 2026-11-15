<!--
	Main navigation (PLAN.md section 9.2): bottom bar on a phone, left column on a desktop.
	First item: the profile button (initials) with a menu "Profile settings" and "Log out".
	Then the six destinations. Last item: the light or dark theme button.
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';
	import Menu from '../admin/Menu.svelte';
	import { api } from '../api';
	import { disableShellPush } from '../push/push';
	import { session } from '../session.svelte';
	import { theme } from '../theme.svelte';

	const items = [
		{ href: '/' as const, label: 'Map', icon: 'M12 2 4 6v16l8-4 8 4V6z M12 2v16' },
		{ href: '/plan' as const, label: 'Plan', icon: 'M6 3h12v18H6z M9 8h6 M9 12h6 M9 16h4' },
		{ href: '/mail' as const, label: 'Mail', icon: 'M3 6h18v12H3z M3 6l9 7 9-7' },
		{ href: '/feed' as const, label: 'Feed', icon: 'M5 5h14 M5 12h14 M5 19h9' },
		{ href: '/compare' as const, label: 'Compare', icon: 'M3 20h18 M6 16V9 M12 16V5 M18 16v-4' },
		{ href: '/admin/settings' as const, label: 'Admin', icon: 'M4 7h10 M18 7h2 M4 17h2 M10 17h10 M16 5v4 M8 15v4' }
	];
	// Old paths of the Admin pages. A redirect page replaces each of them.
	const adminRoutes = ['/admin', '/more', '/data', '/jobs', '/settings'];
	const SUN = 'M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8z M12 2v2 M12 20v2 M4.9 4.9l1.4 1.4 M17.7 17.7l1.4 1.4 M2 12h2 M20 12h2 M4.9 19.1l1.4-1.4 M17.7 6.3l1.4-1.4';
	const MOON = 'M20 14.5A8 8 0 0 1 9.5 4 8 8 0 1 0 20 14.5z';

	let phone = $state(false);

	onMount(() => {
		const mq = window.matchMedia('(max-width: 799px)');
		phone = mq.matches;
		const change = (e: MediaQueryListEvent) => (phone = e.matches);
		mq.addEventListener('change', change);
		return () => mq.removeEventListener('change', change);
	});

	function active(href: string): boolean {
		const path = page.url.pathname;
		if (href === '/') return path === '/';
		if (href === '/admin/settings') return adminRoutes.some((r) => path === r || path.startsWith(r + '/'));
		return path === href || path.startsWith(href + '/');
	}

	const initials = $derived.by(() => {
		const name = (session.user?.display_name || session.user?.username || '').trim();
		const parts = name.split(/\s+/).filter(Boolean);
		const letters = parts.length > 1 ? parts[0][0] + parts[parts.length - 1][0] : name.slice(0, 2);
		return letters.toUpperCase() || '?';
	});
	const nextTheme = $derived(theme.effective === 'dark' ? 'light' : 'dark');

	async function logout() {
		try {
			// MOB-02: in the phone app, remove the push target of this phone while the session exists.
			await disableShellPush();
			await api('/api/auth/logout', { method: 'POST' });
		} finally {
			session.signedOut();
		}
	}

	const profileItems = [
		{ label: 'Profile settings', run: () => void goto(resolve('/admin/profile')) },
		{ label: 'Log out', run: () => void logout() }
	];
</script>

<nav aria-label="Main">
	<div class="slot">
		<Menu label="Profile" items={profileItems} up={phone} align="left" buttonClass="avatar-button">
			<span class="avatar" data-testid="avatar">{initials}</span>
		</Menu>
	</div>
	{#each items as item (item.href)}
		<a href={resolve(item.href)} class:active={active(item.href)} aria-current={active(item.href) ? 'page' : undefined}>
			<svg viewBox="0 0 24 24" aria-hidden="true"><path d={item.icon} /></svg>
			<span>{item.label}</span>
		</a>
	{/each}
	<div class="slot end">
		<button
			type="button"
			class="theme"
			title={`Switch to the ${nextTheme} theme`}
			aria-label={`Switch to the ${nextTheme} theme`}
			data-testid="theme-toggle"
			onclick={() => theme.set(nextTheme)}
		>
			<svg viewBox="0 0 24 24" aria-hidden="true"><path d={theme.effective === 'dark' ? SUN : MOON} /></svg>
		</button>
	</div>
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
		min-width: 0;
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
	.slot {
		flex: none;
		display: grid;
		place-items: center;
		min-width: var(--touch);
	}
	.slot :global(.avatar-button) {
		width: var(--touch);
		height: var(--touch);
		min-height: 0;
		padding: 0;
		border: 0;
		border-radius: 50%;
		background: transparent;
		display: grid;
		place-items: center;
	}
	.avatar {
		width: 36px;
		height: 36px;
		border-radius: 50%;
		display: grid;
		place-items: center;
		background: var(--accent);
		color: var(--accent-text);
		font-size: 0.85rem;
		font-weight: 700;
		letter-spacing: 0.02em;
	}
	.theme {
		width: var(--touch);
		padding: 0;
		border: 0;
		border-radius: 50%;
		background: transparent;
		color: var(--text-2);
		display: grid;
		place-items: center;
	}
	@media (max-width: 799px) {
		nav {
			left: 0;
			right: 0;
			bottom: 0;
			height: calc(var(--nav-h) + var(--safe-bottom));
			padding: 0 calc(4px + var(--safe-right)) var(--safe-bottom) calc(4px + var(--safe-left));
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
			padding: calc(12px + var(--safe-top)) 0 calc(12px + var(--safe-bottom)) var(--safe-left);
			border-right-width: 1px;
		}
		a {
			flex: 0 0 72px;
		}
		.slot {
			min-height: 56px;
		}
		.slot.end {
			margin-top: auto;
		}
	}
</style>
