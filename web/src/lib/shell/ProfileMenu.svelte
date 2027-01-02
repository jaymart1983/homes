<!--
	Standardized user-only ProfileMenu (UX Lock #255 / platform v0.9.1).
	Strictly user-only: Display Name + Email header, Profile, Account, Notifications, divider, Logout.
	NO Admin links, NO Theme toggle clutter, NO App Switcher.
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { resolve } from '$app/paths';
	import { api } from '../api';
	import { notify } from '../notify/notify.svelte';
	import { session } from '../session.svelte';
	import { PLATFORM_VERSION, type AuthConfigResponse } from '../../../vendor/mwap-ui/src/lib/api';

	let open = $state(false);
	let loggingOut = $state(false);
	let imgFailed = $state(false);
	let fetchedVersion = $state('');
	let root = $state<HTMLElement | null>(null);
	let trigger = $state<HTMLButtonElement | null>(null);

	const unread = $derived(notify.unread);
	const badge = $derived(unread > 99 ? '99+' : String(unread));
	const displayName = $derived((session.user?.display_name || session.user?.email || session.user?.username || 'Account').trim());
	const email = $derived((session.user?.email || session.user?.username || '').trim());
	const displayVersion = $derived(fetchedVersion || PLATFORM_VERSION);

	const initials = $derived.by(() => {
		const parts = displayName.split(/\s+/).filter(Boolean);
		const letters = parts.length > 1 ? parts[0][0] + parts[parts.length - 1][0] : displayName.slice(0, 2);
		return letters.toUpperCase() || '?';
	});

	$effect(() => {
		void session.user?.avatar_url;
		imgFailed = false;
	});

	onMount(() => {
		void notify.load();
		void api<AuthConfigResponse>('/auth/config', { quiet401: true })
			.then((cfg) => {
				const label = (cfg.version || cfg.platform_version || '').trim();
				if (label) fetchedVersion = label;
			})
			.catch(() => {
				// Fall back to PLATFORM_VERSION cleanly if /auth/config is unavailable.
			});
	});

	function toggle() {
		open = !open;
		if (open) void notify.load();
	}

	function close() {
		open = false;
	}

	function outside(e: Event) {
		if (open && root && e.target instanceof Node && !root.contains(e.target)) open = false;
	}

	function onKeyDown(e: KeyboardEvent) {
		if (e.key === 'Escape' && open) {
			open = false;
			trigger?.focus();
		}
	}

	async function logout() {
		if (loggingOut) return;
		loggingOut = true;
		open = false;
		try {
			await api('/api/auth/logout', { method: 'POST' });
		} finally {
			loggingOut = false;
			session.signedOut();
		}
	}
</script>

<svelte:window onclick={outside} onkeydown={onKeyDown} />

<div class="profile-menu" bind:this={root}>
	<button
		bind:this={trigger}
		type="button"
		class="avatar-button"
		aria-label={unread ? `Account menu for ${displayName}, ${unread} unread notifications` : `Account menu for ${displayName}`}
		title={displayName}
		aria-haspopup="menu"
		aria-expanded={open}
		onclick={toggle}
		data-testid="profile-button"
	>
		{#if session.user?.avatar_url && !imgFailed}
			<img
				src={session.user.avatar_url}
				alt=""
				width="38"
				height="38"
				class="avatar-img"
				referrerpolicy="no-referrer"
				onerror={() => (imgFailed = true)}
				data-testid="avatar"
			/>
		{:else}
			<span class="avatar" data-testid="avatar">{initials}</span>
		{/if}
		{#if unread > 0}<span class="badge" data-testid="notify-badge">{badge}</span>{/if}
	</button>

	{#if open}
		<div class="popup" role="menu" aria-label="User menu" data-testid="profile-popup">
			<div class="who">
				<strong class="identity-name">{displayName}</strong>
				{#if email}<span class="identity-email">{email}</span>{/if}
			</div>

			<div class="menu-group">
				<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
				<a href={`${resolve('/profile')}#profile`} class="menu-item" role="menuitem" onclick={close}>
					<span>Profile</span>
				</a>
				<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
				<a href={`${resolve('/profile')}#account`} class="menu-item" role="menuitem" onclick={close}>
					<span>Account</span>
				</a>
				<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
				<a href={`${resolve('/profile')}#notifications`} class="menu-item" role="menuitem" onclick={close}>
					<span>Notifications</span>
					{#if unread > 0}
						<span class="mwap-pill info menu-badge">{badge}</span>
					{/if}
				</a>
			</div>

			<div class="menu-divider" role="separator"></div>

			<button type="button" class="menu-item logout" role="menuitem" disabled={loggingOut} onclick={logout}>
				<span>{loggingOut ? 'Logging out…' : 'Logout'}</span>
			</button>

			<div class="menu-divider" role="separator"></div>

			<div class="menu-version" data-version-footer aria-label={`Version ${displayVersion}`}>
				{displayVersion}
			</div>
		</div>
	{/if}
</div>

<style>
	.profile-menu {
		position: fixed;
		z-index: 30;
		top: calc(6px + var(--safe-top));
		left: calc(6px + var(--safe-left));
	}
	.avatar-button {
		position: relative;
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
	.avatar,
	.avatar-img {
		width: 38px;
		height: 38px;
		border-radius: 50%;
		box-shadow: var(--shadow);
	}
	.avatar-img {
		object-fit: cover;
		display: block;
		border: 1px solid var(--border);
	}
	.avatar {
		display: grid;
		place-items: center;
		background: var(--accent);
		color: var(--accent-text);
		font-size: 0.85rem;
		font-weight: 700;
		letter-spacing: 0.02em;
	}
	.badge {
		position: absolute;
		top: 0;
		right: 0;
		min-width: 18px;
		height: 18px;
		padding: 0 5px;
		border-radius: 9px;
		background: var(--danger);
		color: #fff;
		font-size: 0.7rem;
		font-weight: 700;
		line-height: 18px;
		text-align: center;
	}
	.popup {
		position: absolute;
		top: calc(100% + 4px);
		left: 0;
		width: min(260px, calc(100vw - 12px - var(--safe-left) - var(--safe-right)));
		display: grid;
		gap: 4px;
		padding: 8px;
		border: var(--card-border, 1px solid var(--border-subtle));
		border-radius: var(--r-lg, var(--radius));
		background: var(--surface-bg, var(--surface));
		box-shadow: var(--shadow-float, var(--shadow));
		backdrop-filter: blur(var(--surface-blur, 0px));
		-webkit-backdrop-filter: blur(var(--surface-blur, 0px));
	}
	.who {
		display: grid;
		gap: 2px;
		padding: 6px 8px 8px;
		border-bottom: 1px solid var(--border-subtle, var(--border));
		min-width: 0;
	}
	.identity-name {
		font-size: 0.9rem;
		white-space: nowrap;
		overflow: hidden;
		text-overflow: ellipsis;
	}
	.identity-email {
		font-size: 0.78rem;
		color: var(--text-2);
		white-space: nowrap;
		overflow: hidden;
		text-overflow: ellipsis;
	}
	.menu-group {
		display: grid;
		gap: 2px;
	}
	.menu-item {
		box-sizing: border-box;
		width: 100%;
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: 8px;
		min-height: var(--touch);
		padding: 0 10px;
		border: 0;
		border-radius: 6px;
		background: transparent;
		color: var(--text);
		font-size: 0.9rem;
		font-weight: 500;
		text-decoration: none;
		text-align: left;
		cursor: pointer;
	}
	.menu-item:hover:not(:disabled),
	.menu-item:focus-visible {
		background: var(--surface-2);
	}
	.menu-badge {
		padding: 1px 8px;
	}
	.menu-divider {
		height: 1px;
		margin: 4px 0;
		background: var(--border-subtle, var(--border));
	}
	.logout {
		color: var(--danger);
		font-weight: 600;
	}
	.menu-version {
		padding: 4px 10px 2px;
		font-family: var(--font-mono);
		font-size: 0.75rem;
		color: var(--text-2);
		text-align: center;
		white-space: nowrap;
		overflow: hidden;
		text-overflow: ellipsis;
		user-select: text;
	}
</style>
