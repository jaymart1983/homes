<!--
	The Profile button on the map (AIR-PLAN S2). It replaces the nav bar. It sits in the top left corner of the map.
	The button shows the initials and the unread count. The popup holds the pages Profile, Feed and Admin,
	the theme picker, the notifications and Log out. Owner, 2026-11-19: "Drive with me" is not here. A long press on
	"Locate me" on the map starts it (lib/map/locate.ts).
	The notifications come from GET /api/notifications (AIR-PLAN 3.4). A tap marks one read and opens its link.
	"Install app" (owner, 2026-11-19) shows while the browser can install the app (lib/pwa/install.svelte.ts).
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { api } from '../api';
	import { date } from '../format';
	import { notify } from '../notify/notify.svelte';
	import { install } from '../pwa/install.svelte';
	import { appPath } from '../push/payload';
	import { session } from '../session.svelte';
	import { theme } from '../theme.svelte';
	import type { ThemePref } from '../prefs';

	interface Note {
		id: number;
		kind: string;
		title: string;
		body: string;
		link: string;
		created_at: string;
		read_at: string | null;
	}

	const THEMES: { id: ThemePref; label: string }[] = [
		{ id: 'light', label: 'Light' },
		{ id: 'dark', label: 'Dark' },
		{ id: 'system', label: 'System' }
	];
	const PAGES = [
		{ href: '/profile' as const, label: 'Profile' },
		{ href: '/mortgage' as const, label: 'Mortgage' },
		{ href: '/feed' as const, label: 'Feed' },
		{ href: '/admin/settings' as const, label: 'Admin' }
	];

	let open = $state(false);
	let root = $state<HTMLElement | null>(null);
	let notes = $state<Note[]>([]);
	// The unread count of the last list answer. The notify store of S4 polls the live count.
	let listUnread = $state(0);
	let notesFailed = $state(false);
	// iPhone: a tap on "Install app" shows the Home Screen hint.
	let installHint = $state(false);

	async function installTap() {
		if (install.kind === 'ios') {
			installHint = !installHint;
			return;
		}
		open = false;
		try {
			await install.prompt();
		} catch {
			// The browser refused the dialog. Nothing changes.
		}
	}

	interface Usage {
		spend: { cap_usd: number; spent_usd: number; resets_on: string };
		by_kind: { kind: string; usd: number }[];
		today_usd: number;
	}
	let usage = $state<Usage | null>(null);
	const usedPct = $derived(usage && usage.spend.cap_usd > 0 ? Math.min(100, (usage.spend.spent_usd / usage.spend.cap_usd) * 100) : 0);
	const usd = (n: number) => `$${n.toFixed(2)}`;

	async function loadUsage() {
		try {
			usage = await api<Usage>('/api/air/usage');
		} catch {
			// The popup then shows no usage block.
			usage = null;
		}
	}

	const unread = $derived(Math.max(notify.unread, listUnread));
	const badge = $derived(unread > 99 ? '99+' : String(unread));

	const initials = $derived.by(() => {
		const name = (session.user?.display_name || session.user?.username || '').trim();
		const parts = name.split(/\s+/).filter(Boolean);
		const letters = parts.length > 1 ? parts[0][0] + parts[parts.length - 1][0] : name.slice(0, 2);
		return letters.toUpperCase() || '?';
	});

	async function loadNotes() {
		try {
			const r = await api<{ items: Note[]; unread_count: number }>('/api/notifications');
			notes = r.items.slice(0, 20);
			listUnread = r.unread_count;
			notesFailed = false;
		} catch {
			// The popup then shows no list. The other items still work.
			notesFailed = true;
		}
	}

	async function markRead(body: { ids: number[] } | { all: true }) {
		try {
			const r = await api<{ unread_count: number }>('/api/notifications/read', { method: 'POST', body });
			listUnread = r.unread_count;
			const now = new Date().toISOString();
			notes = notes.map((n) => ('all' in body || body.ids.includes(n.id) ? { ...n, read_at: n.read_at ?? now } : n));
		} catch {
			// The count stays. The next load corrects it.
		}
		void notify.load();
	}

	onMount(() => {
		void notify.load();
		void loadNotes();
	});

	function toggle() {
		open = !open;
		if (open) {
			void loadNotes();
			void loadUsage();
		}
	}

	function outside(e: Event) {
		if (open && root && e.target instanceof Node && !root.contains(e.target)) open = false;
	}

	async function openNote(n: Note) {
		open = false;
		if (!n.read_at) await markRead({ ids: [n.id] });
		// appPath() keeps an app path only. Each other value gives the map.
		// eslint-disable-next-line svelte/no-navigation-without-resolve
		await goto(appPath(n.link));
	}

	async function logout() {
		open = false;
		try {
			await api('/api/auth/logout', { method: 'POST' });
		} finally {
			session.signedOut();
		}
	}
</script>

<svelte:window onclick={outside} onkeydown={(e) => e.key === 'Escape' && (open = false)} />

<div class="profile-menu" bind:this={root}>
	<button
		type="button"
		class="avatar-button"
		aria-label={unread ? `Profile, ${unread} unread` : 'Profile'}
		title="Profile"
		aria-haspopup="dialog"
		aria-expanded={open}
		onclick={toggle}
		data-testid="profile-button"
	>
		<span class="avatar" data-testid="avatar">{initials}</span>
		{#if unread > 0}<span class="badge" data-testid="notify-badge">{badge}</span>{/if}
	</button>

	{#if open}
		<div class="popup" role="dialog" aria-label="Profile menu" data-testid="profile-popup">
			<div class="who">
				<img class="brand-mark" src="/logo.svg" alt="" width="24" height="24" />
				<strong>{session.user?.display_name ?? session.user?.username ?? ''}</strong>
			</div>

			{#if install.kind !== 'none'}
				<button type="button" class="item" aria-expanded={install.kind === 'ios' ? installHint : undefined} onclick={installTap} data-testid="install-item">
					<span>Install app</span>
				</button>
				{#if installHint && install.kind === 'ios'}
					<p class="install-hint" role="status" data-testid="install-item-hint">Tap Share, then Add to Home Screen</p>
				{/if}
			{/if}

			<nav class="pages" aria-label="Pages">
				{#each PAGES as p (p.href)}
					<a href={resolve(p.href)} onclick={() => (open = false)}>{p.label}</a>
				{/each}
			</nav>

			{#if session.ssoApps.length > 0}
				<section class="apps" aria-label="Apps" data-testid="app-switcher">
					<div class="notes-head">
						<span class="label">Apps</span>
					</div>
					<nav class="pages" aria-label="Switch app">
						{#each session.ssoApps as app (app.slug)}
							<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
							<a href={session.ssoEnabled ? `/auth/sso/launch?app=${encodeURIComponent(app.slug)}` : app.origin} rel="noopener noreferrer" onclick={() => (open = false)}>
								<span>{app.name}</span>
							</a>
						{/each}
					</nav>
				</section>
			{/if}

			<div class="theme" role="radiogroup" aria-label="Theme">
				{#each THEMES as t (t.id)}
					<button type="button" role="radio" aria-checked={theme.pref === t.id} class:on={theme.pref === t.id} onclick={() => theme.set(t.id)}>{t.label}</button>
				{/each}
			</div>

			{#if usage}
				<section class="usage" aria-label="AI usage" data-testid="ai-usage">
					<div class="usage-head">
						<span class="label">AI usage</span>
						<span class="usage-total" title={`Resets ${usage.spend.resets_on}`}>{usd(usage.spend.spent_usd)} / {usd(usage.spend.cap_usd)}</span>
					</div>
					<div class="bar" role="meter" aria-valuemin="0" aria-valuemax={usage.spend.cap_usd} aria-valuenow={usage.spend.spent_usd} aria-label="Spent this month">
						<span class:warn={usedPct >= 80} style:width={`${usedPct}%`}></span>
					</div>
					<ul class="usage-rows">
						<li><span>Today</span><span>{usd(usage.today_usd)}</span></li>
						{#each usage.by_kind as k (k.kind)}
							<li><span>{k.kind}</span><span>{usd(k.usd)}</span></li>
						{/each}
					</ul>
				</section>
			{/if}

			<section class="notes" aria-label="Notifications">
				<div class="notes-head">
					<span class="label">Notifications</span>
					{#if unread > 0}<button type="button" class="link" onclick={() => markRead({ all: true })}>Mark all read</button>{/if}
				</div>
				{#if notes.length}
					<ul data-testid="notify-list">
						{#each notes as n (n.id)}
							<li>
								<button type="button" class="note-row" class:unread={!n.read_at} onclick={() => openNote(n)}>
									<span class="note-title">{n.title}</span>
									{#if n.body}<span class="note-body">{n.body}</span>{/if}
									<span class="note-when">{date(n.created_at) ?? ''}</span>
								</button>
							</li>
						{/each}
					</ul>
				{:else}
					<p class="muted empty">{notesFailed ? 'Not available' : 'None'}</p>
				{/if}
			</section>

			<button type="button" class="logout" onclick={logout}>Log out</button>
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
	.avatar {
		width: 38px;
		height: 38px;
		border-radius: 50%;
		display: grid;
		place-items: center;
		background: var(--accent);
		color: var(--accent-text);
		font-size: 0.85rem;
		font-weight: 700;
		letter-spacing: 0.02em;
		box-shadow: var(--shadow);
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
		width: min(320px, calc(100vw - 12px - var(--safe-left) - var(--safe-right)));
		max-height: calc(100dvh - 64px - var(--safe-top));
		overflow-y: auto;
		display: flex;
		flex-direction: column;
		gap: 8px;
		padding: 8px;
		border: 1px solid var(--border);
		border-radius: var(--radius);
		background: var(--surface);
		box-shadow: var(--shadow);
	}
	.who {
		display: flex;
		align-items: center;
		gap: 8px;
		padding: 4px 8px 0;
		overflow-wrap: anywhere;
	}
	.brand-mark {
		width: 24px;
		height: 24px;
		border-radius: 6px;
		flex: none;
	}
	.apps {
		border-top: 1px solid var(--border);
		padding-top: 4px;
	}
	.pages {
		display: flex;
		flex-direction: column;
	}
	.item {
		display: flex;
		justify-content: space-between;
		align-items: center;
		min-height: var(--touch);
		padding: 0 10px;
		border-radius: 8px;
	}
	/* A tooltip-style label under "Install app". */
	.install-hint {
		margin: 0 4px;
		padding: 6px 10px;
		border-radius: 8px;
		background: var(--text);
		color: var(--bg);
		font-size: 0.8rem;
	}
	.pages a {
		display: flex;
		align-items: center;
		min-height: var(--touch);
		padding: 0 8px;
		border-radius: 6px;
		color: var(--text);
		text-decoration: none;
	}
	.pages a:hover,
	.pages a:focus-visible,
	.note-row:hover,
	.note-row:focus-visible,
	.logout:hover {
		background: var(--surface-2);
	}
	.theme {
		display: grid;
		grid-template-columns: repeat(3, 1fr);
		gap: 2px;
		padding: 2px;
		border-radius: var(--radius);
		background: var(--surface-2);
	}
	.theme button {
		min-width: 0;
		padding: 0 4px;
		border: 0;
		background: transparent;
	}
	.theme button.on {
		background: var(--surface);
		color: var(--accent);
		font-weight: 600;
		box-shadow: var(--shadow);
	}
	.usage {
		padding: 8px 12px;
		border-top: 1px solid var(--border, #ddd);
	}
	.usage-head {
		display: flex;
		justify-content: space-between;
		align-items: baseline;
		font-size: 0.85rem;
	}
	.usage-total {
		font-variant-numeric: tabular-nums;
		font-weight: 600;
	}
	.bar {
		height: 6px;
		margin: 6px 0;
		border-radius: 3px;
		background: var(--surface-2, #e8e8e8);
		overflow: hidden;
	}
	.bar span {
		display: block;
		height: 100%;
		background: var(--accent, #2563eb);
	}
	.bar span.warn {
		background: #d97706;
	}
	.usage-rows {
		list-style: none;
		margin: 0;
		padding: 0;
		font-size: 0.8rem;
	}
	.usage-rows li {
		display: flex;
		justify-content: space-between;
		font-variant-numeric: tabular-nums;
		padding: 1px 0;
	}
	.notes {
		border-top: 1px solid var(--border);
		padding-top: 4px;
	}
	.notes-head {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: 8px;
		padding: 0 8px;
		min-height: 32px;
	}
	.label {
		font-size: 0.85rem;
		color: var(--text-2);
	}
	.link {
		min-height: 32px;
		padding: 0 4px;
		border: 0;
		background: transparent;
		color: var(--accent);
		font-size: 0.85rem;
	}
	.notes ul {
		list-style: none;
		margin: 0;
		padding: 0;
	}
	.note-row {
		width: 100%;
		display: flex;
		flex-direction: column;
		align-items: flex-start;
		gap: 2px;
		padding: 6px 8px;
		border: 0;
		border-radius: 6px;
		background: transparent;
		text-align: left;
	}
	.note-row.unread .note-title {
		font-weight: 700;
	}
	.note-title,
	.note-body {
		max-width: 100%;
		overflow-wrap: anywhere;
	}
	.note-body,
	.note-when {
		font-size: 0.8rem;
		color: var(--text-2);
	}
	.empty {
		margin: 4px 8px;
		font-size: 0.9rem;
	}
	.logout {
		border: 0;
		border-top: 1px solid var(--border);
		border-radius: 0 0 6px 6px;
		background: transparent;
		color: var(--danger);
		text-align: left;
		padding: 0 8px;
	}
</style>
