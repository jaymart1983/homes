<!-- Profile, Account, Notifications & Appearance (platform/v0.15.0 ProfileSettingsPanel + AppearanceSettingsPanel). -->
<script lang="ts">
	import { onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import { api } from '../../lib/api';
	import { date } from '../../lib/format';
	import { notify } from '../../lib/notify/notify.svelte';
	import { appPath } from '../../lib/push/payload';
	import { session } from '../../lib/session.svelte';
	import type { SessionUser } from '../../../vendor/mwap-ui/src/lib/api';
	import AppearanceSettingsPanel from '../../../vendor/mwap-ui/src/lib/components/AppearanceSettingsPanel.svelte';
	import ProfileSettingsPanel from '../../../vendor/mwap-ui/src/lib/components/ProfileSettingsPanel.svelte';

	interface Note {
		id: number;
		kind: string;
		title: string;
		body: string;
		link: string;
		created_at: string;
		read_at: string | null;
	}

	let notes = $state<Note[]>([]);
	let listUnread = $state(0);
	let notesFailed = $state(false);

	const unread = $derived(Math.max(notify.unread, listUnread));

	const panelUser = $derived<SessionUser | null>(
		session.user
			? {
					id: String(session.user.id),
					email: session.user.email ?? session.user.username,
					display_name: session.user.display_name ?? '',
					avatar_url: session.user.avatar_url ?? '',
					role: session.user.role,
					profile: session.user.profile
				}
			: null
	);

	function handleProfileUpdated(updated: SessionUser) {
		session.patchUser({
			display_name: updated.display_name,
			avatar_url: updated.avatar_url,
			profile: updated.profile
		});
	}

	async function handleLogout() {
		try {
			await api('/api/auth/logout', { method: 'POST' });
		} finally {
			session.signedOut();
		}
	}

	async function loadNotes() {
		try {
			const r = await api<{ items: Note[]; unread_count: number }>('/api/notifications');
			notes = r.items.slice(0, 30);
			listUnread = r.unread_count;
			notesFailed = false;
		} catch {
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
			// Ignore transient failures.
		}
		void notify.load();
	}

	async function openNote(n: Note) {
		if (!n.read_at) await markRead({ ids: [n.id] });
		// eslint-disable-next-line svelte/no-navigation-without-resolve
		await goto(appPath(n.link));
	}

	onMount(() => {
		void notify.load();
		void loadNotes();
	});
</script>

<svelte:head><title>Profile · Homes</title></svelte:head>

<main class="page">
	<h1 class="sr">Profile</h1>

	<ProfileSettingsPanel
		user={panelUser}
		enabledFields={session.user?.profile_fields}
		onUpdated={handleProfileUpdated}
		onLogout={handleLogout}
		onLogoutAll={() => session.signedOut()}
	/>

	<section id="notifications" class="card" aria-labelledby="notifications-h">
		<div class="head-row">
			<h2 id="notifications-h">Notifications</h2>
			{#if unread > 0}
				<button type="button" class="link" onclick={() => markRead({ all: true })}>Mark all read</button>
			{/if}
		</div>
		{#if notes.length}
			<ul class="note-list" data-testid="notify-list">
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
			<p class="muted">{notesFailed ? 'Notifications unavailable right now.' : 'No notifications yet.'}</p>
		{/if}
	</section>

	<div id="appearance">
		<AppearanceSettingsPanel />
	</div>
</main>

<style>
	.page {
		display: grid;
		gap: 16px;
	}
	.head-row {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: 8px;
	}
	.head-row h2 {
		margin-top: 0;
	}
	.link {
		min-height: 32px;
		padding: 0 6px;
		border: 0;
		background: transparent;
		color: var(--accent);
		font-size: 0.9rem;
	}
	.note-list {
		list-style: none;
		margin: 0;
		padding: 0;
		display: grid;
		gap: 4px;
	}
	.note-row {
		width: 100%;
		display: flex;
		flex-direction: column;
		align-items: flex-start;
		gap: 2px;
		padding: 8px;
		border: 0;
		border-radius: 6px;
		background: transparent;
		text-align: left;
	}
	.note-row:hover,
	.note-row:focus-visible {
		background: var(--surface-2);
	}
	.note-row.unread .note-title {
		font-weight: 700;
	}
	.note-body,
	.note-when {
		font-size: 0.85rem;
		color: var(--text-2);
	}
	.sr {
		position: absolute;
		width: 1px;
		height: 1px;
		overflow: hidden;
		clip-path: inset(50%);
	}
</style>
