<!-- Admin > Settings > Users: manage Google OIDC allowlisted emails and queue HTML welcome emails. -->
<script lang="ts">
	import { onMount } from 'svelte';
	import { api, errorText } from '../api';
	import { date } from '../format';
	import { session } from '../session.svelte';
	import InfoTip from './InfoTip.svelte';

	interface AdminUserRow {
		id: number;
		username: string;
		email: string | null;
		display_name: string;
		role: 'admin' | 'member';
		google_linked: boolean;
		disabled: boolean;
		invited_at: string | null;
		welcome_sent_at: string | null;
		last_login_at: string | null;
		welcome_status: 'pending' | 'sent' | 'failed' | 'dead' | null;
		welcome_error: string | null;
	}

	let users = $state<AdminUserRow[]>([]);
	let emailEnabled = $state(false);
	let loading = $state(true);
	let busy = $state(false);
	let error = $state('');
	let notice = $state('');

	let email = $state('');
	let displayName = $state('');
	let role = $state<'member' | 'admin'>('member');
	let sendWelcome = $state(true);

	async function load() {
		error = '';
		try {
			const r = await api<{ users: AdminUserRow[]; email_enabled: boolean }>('/api/admin/users');
			users = r.users;
			emailEnabled = r.email_enabled;
		} catch (err) {
			error = errorText(err);
		} finally {
			loading = false;
		}
	}

	onMount(load);

	async function invite(e: SubmitEvent) {
		e.preventDefault();
		busy = true;
		error = '';
		notice = '';
		try {
			const r = await api<{ user: AdminUserRow; welcome_queued: boolean }>('/api/admin/users', {
				method: 'POST',
				body: {
					email: email.trim(),
					display_name: displayName.trim() || null,
					role,
					send_welcome: sendWelcome
				}
			});
			email = '';
			displayName = '';
			role = 'member';
			notice = r.welcome_queued
				? `Added ${r.user.email} and queued welcome email.`
				: `Added ${r.user.email} to the allowlist.`;
			await load();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function resend(u: AdminUserRow) {
		busy = true;
		error = '';
		notice = '';
		try {
			await api(`/api/admin/users/${u.id}/resend-welcome`, { method: 'POST' });
			notice = `Queued welcome email to ${u.email}.`;
			await load();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function changeRole(u: AdminUserRow, nextRole: 'admin' | 'member') {
		busy = true;
		error = '';
		notice = '';
		try {
			await api(`/api/admin/users/${u.id}`, { method: 'PATCH', body: { role: nextRole } });
			await load();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function toggleDisabled(u: AdminUserRow) {
		busy = true;
		error = '';
		notice = '';
		try {
			await api(`/api/admin/users/${u.id}`, { method: 'PATCH', body: { disabled: !u.disabled } });
			await load();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function removeInvite(u: AdminUserRow) {
		busy = true;
		error = '';
		notice = '';
		try {
			await api(`/api/admin/users/${u.id}`, { method: 'DELETE' });
			await load();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	function welcomeLabel(u: AdminUserRow): string | null {
		if (u.welcome_status === 'sent') return 'Welcome sent';
		if (u.welcome_status === 'pending') return 'Welcome queued';
		if (u.welcome_status === 'failed' || u.welcome_status === 'dead') return 'Welcome failed';
		return null;
	}
</script>

<section class="card" aria-labelledby="users-admin-h">
	<h2 id="users-admin-h">
		Allowed users
		<InfoTip text="Only Google accounts listed here (or in SCOUT_ALLOWED_EMAILS) can sign in. Adding an email queues an HTML welcome email with your Homes login link." />
	</h2>

	<form class="invite-form" onsubmit={invite}>
		<div class="row">
			<input
				type="email"
				placeholder="alice@example.com"
				aria-label="Google email address"
				bind:value={email}
				required
				disabled={busy}
			/>
			<input
				type="text"
				placeholder="Name (optional)"
				aria-label="Display name"
				maxlength="80"
				bind:value={displayName}
				disabled={busy}
			/>
			<select aria-label="Role" bind:value={role} disabled={busy}>
				<option value="member">Member</option>
				<option value="admin">Admin</option>
			</select>
		</div>
		<div class="row foot">
			<label class="chk">
				<input type="checkbox" bind:checked={sendWelcome} disabled={busy} />
				<span>Send HTML welcome email with login link</span>
			</label>
			<button type="submit" class="primary" disabled={busy}>Add user</button>
		</div>
		{#if sendWelcome && !emailEnabled && !loading}
			<p class="muted small">Cloudflare Email Sending is currently disabled; the welcome email will queue until enabled.</p>
		{/if}
	</form>

	{#if notice}<p class="ok small" role="status">{notice}</p>{/if}
	{#if error}<p class="error" role="alert">{error}</p>{/if}

	{#if loading}
		<p class="muted">Loading users…</p>
	{:else}
		<ul class="users">
			{#each users as u (u.id)}
				<li class:off={u.disabled}>
					<div class="meta">
						<div class="top">
							<strong>{u.display_name}</strong>
							{#if u.id === session.user?.id}<span class="pill">You</span>{/if}
							{#if u.disabled}
								<span class="pill warn">Disabled</span>
							{:else if u.google_linked}
								<span class="pill ok-pill">Google linked</span>
							{:else}
								<span class="pill">Invited</span>
							{/if}
							{#if welcomeLabel(u)}
								<span class="pill" title={u.welcome_error ?? undefined}>{welcomeLabel(u)}</span>
							{/if}
						</div>
						<div class="muted small">
							{u.email ?? u.username}
							{#if u.last_login_at} · Last login {date(u.last_login_at)}{/if}
						</div>
					</div>
					<div class="controls">
						<select
							aria-label="Role for {u.display_name}"
							value={u.role}
							disabled={busy || u.disabled}
							onchange={(e) => changeRole(u, (e.currentTarget as HTMLSelectElement).value as 'admin' | 'member')}
						>
							<option value="member">Member</option>
							<option value="admin">Admin</option>
						</select>
						{#if !u.disabled && u.email}
							<button type="button" onclick={() => resend(u)} disabled={busy}>Resend welcome</button>
						{/if}
						{#if u.id !== session.user?.id}
							<button type="button" onclick={() => toggleDisabled(u)} disabled={busy}>
								{u.disabled ? 'Enable' : 'Disable'}
							</button>
							{#if !u.google_linked && !u.last_login_at}
								<button type="button" onclick={() => removeInvite(u)} disabled={busy}>Remove</button>
							{/if}
						{/if}
					</div>
				</li>
			{/each}
		</ul>
	{/if}
</section>

<style>
	.invite-form {
		margin-bottom: 14px;
	}
	.row {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
		margin-bottom: 8px;
	}
	.row input[type='email'],
	.row input[type='text'] {
		flex: 1 1 160px;
		min-width: 0;
	}
	.foot {
		align-items: center;
		justify-content: space-between;
	}
	.chk {
		display: inline-flex;
		align-items: center;
		gap: 8px;
		margin: 0;
		font-size: 0.9rem;
	}
	.chk input {
		width: 18px;
		height: 18px;
		min-height: 18px;
	}
	.users {
		list-style: none;
		padding: 0;
		margin: 0;
	}
	.users li {
		display: flex;
		flex-wrap: wrap;
		justify-content: space-between;
		align-items: center;
		gap: 10px;
		padding: 10px 0;
		border-top: 1px solid var(--border);
	}
	.users li.off {
		opacity: 0.65;
	}
	.meta {
		min-width: 0;
	}
	.top {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 6px;
	}
	.controls {
		display: flex;
		flex-wrap: wrap;
		gap: 6px;
		align-items: center;
	}
	.pill {
		font-size: 0.74rem;
		padding: 1px 7px;
		border-radius: 999px;
		border: 1px solid var(--border);
		color: var(--muted);
	}
	.ok-pill {
		border-color: var(--accent);
		color: var(--accent);
	}
	.warn {
		border-color: var(--error, #b3261e);
		color: var(--error, #b3261e);
	}
	.ok {
		color: var(--accent);
	}
	.small {
		font-size: 0.84rem;
	}
</style>
