<!-- Whole-account collaboration settings + one-time 6-digit Home Screen PWA sign-in code generator. -->
<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import InfoTip from '../admin/InfoTip.svelte';
	import { api, errorText } from '../api';
	import {
		leaveIncomingAccountShare,
		listAccountShares,
		listSharePeople,
		revokeOutgoingAccountShare,
		upsertAccountShare,
		type AccountShareRow,
		type SharePermission,
		type SharePerson
	} from './api';

	let people = $state<SharePerson[]>([]);
	let outgoing = $state<AccountShareRow[]>([]);
	let incoming = $state<AccountShareRow[]>([]);
	let selectedUserId = $state<number>(0);
	let permission = $state<SharePermission>('edit');
	let busy = $state(false);
	let error = $state('');

	let deviceCode = $state('');
	let secondsLeft = $state(0);
	let codeBusy = $state(false);
	let codeError = $state('');
	let timer: ReturnType<typeof setInterval> | null = null;

	async function load() {
		error = '';
		try {
			const [p, s] = await Promise.all([listSharePeople(), listAccountShares()]);
			people = p;
			outgoing = s.outgoing;
			incoming = s.incoming;
			if (!selectedUserId && p.length > 0) {
				const unshared = p.find((u) => !s.outgoing.some((o) => o.user_id === u.id));
				selectedUserId = (unshared ?? p[0]).id;
			}
		} catch (err) {
			error = errorText(err);
		}
	}

	onMount(load);
	onDestroy(() => {
		if (timer) clearInterval(timer);
	});

	async function addCollaborator(e: SubmitEvent) {
		e.preventDefault();
		if (!selectedUserId) return;
		busy = true;
		error = '';
		try {
			await upsertAccountShare(selectedUserId, permission);
			await load();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function updatePerm(row: AccountShareRow, next: SharePermission) {
		busy = true;
		error = '';
		try {
			await upsertAccountShare(row.user_id, next);
			await load();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function revokeOutgoing(row: AccountShareRow) {
		busy = true;
		error = '';
		try {
			await revokeOutgoingAccountShare(row.user_id);
			await load();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function leaveIncoming(row: AccountShareRow) {
		busy = true;
		error = '';
		try {
			await leaveIncomingAccountShare(row.user_id);
			await load();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function generateDeviceCode() {
		codeBusy = true;
		codeError = '';
		try {
			const r = await api<{ code: string; expires_in: number }>('/api/auth/device-code', { method: 'POST' });
			deviceCode = r.code;
			secondsLeft = r.expires_in;
			if (timer) clearInterval(timer);
			timer = setInterval(() => {
				secondsLeft = Math.max(0, secondsLeft - 1);
				if (secondsLeft === 0) {
					deviceCode = '';
					if (timer) clearInterval(timer);
					timer = null;
				}
			}, 1000);
		} catch (err) {
			codeError = errorText(err);
		} finally {
			codeBusy = false;
		}
	}
</script>

<section class="card" aria-labelledby="sharing-h">
	<h2 id="sharing-h">
		Sharing &amp; collaboration
		<InfoTip text="Your ratings, favorites, Files, saved searches, saved areas, and mortgage profile are private by default. Share your whole account here for full collaboration, or share individual items from their own page. Your main AiR chat stays private." />
	</h2>

	{#if people.length > 0}
		<form class="add-row" onsubmit={addCollaborator}>
			<select aria-label="Share account with" bind:value={selectedUserId} disabled={busy}>
				{#each people as u (u.id)}
					<option value={u.id}>{u.display_name}{u.email ? ` (${u.email})` : ''}</option>
				{/each}
			</select>
			<select aria-label="Account share permission" bind:value={permission} disabled={busy}>
				<option value="edit">Can edit</option>
				<option value="view">Can view</option>
			</select>
			<button type="submit" class="primary" disabled={busy || !selectedUserId}>Share account</button>
		</form>
	{:else}
		<p class="muted small">Invite friends or family in Users to collaborate.</p>
	{/if}

	<h3>People with access to my account</h3>
	{#if outgoing.length === 0}
		<p class="muted small">Private — only you can see your account data unless you share individual items.</p>
	{:else}
		<ul class="rows">
			{#each outgoing as row (row.id)}
				<li>
					<div>
						<strong>{row.display_name}</strong>
						{#if row.email}<div class="muted small">{row.email}</div>{/if}
					</div>
					<div class="actions">
						<select
							aria-label="Permission for {row.display_name}"
							value={row.permission}
							disabled={busy}
							onchange={(e) => updatePerm(row, (e.currentTarget as HTMLSelectElement).value as SharePermission)}
						>
							<option value="edit">Edit</option>
							<option value="view">View</option>
						</select>
						<button type="button" onclick={() => revokeOutgoing(row)} disabled={busy}>Revoke</button>
					</div>
				</li>
			{/each}
		</ul>
	{/if}

	<h3>Accounts shared with me</h3>
	{#if incoming.length === 0}
		<p class="muted small">Nobody has shared their full account with you yet.</p>
	{:else}
		<ul class="rows">
			{#each incoming as row (row.id)}
				<li>
					<div>
						<strong>{row.display_name}</strong>
						<span class="pill">{row.permission === 'edit' ? 'Can edit' : 'View only'}</span>
						{#if row.email}<div class="muted small">{row.email}</div>{/if}
					</div>
					<button type="button" onclick={() => leaveIncoming(row)} disabled={busy}>Leave</button>
				</li>
			{/each}
		</ul>
	{/if}

	{#if error}<p class="error" role="alert">{error}</p>{/if}
</section>

<section class="card" aria-labelledby="pwa-code-h">
	<h2 id="pwa-code-h">
		Home Screen sign-in code
		<InfoTip text="On iPhone, Home Screen web apps keep separate cookies from Safari. Generate a 2-minute 6-digit code here and enter it on the Home Screen login page." />
	</h2>
	{#if deviceCode}
		<div class="code-box" data-testid="device-code-value">
			<span class="code">{deviceCode.slice(0, 3)} {deviceCode.slice(3)}</span>
			<span class="muted small">Expires in {secondsLeft}s</span>
		</div>
	{/if}
	<button type="button" onclick={generateDeviceCode} disabled={codeBusy}>
		{deviceCode ? 'Generate new code' : 'Generate 6-digit code'}
	</button>
	{#if codeError}<p class="error" role="alert">{codeError}</p>{/if}
</section>

<style>
	h3 {
		font-size: 0.92rem;
		margin: 14px 0 6px;
		color: var(--muted);
	}
	.add-row {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
		margin-bottom: 10px;
	}
	.add-row select {
		flex: 1 1 140px;
		min-width: 0;
	}
	.rows {
		list-style: none;
		padding: 0;
		margin: 0;
	}
	.rows li {
		display: flex;
		justify-content: space-between;
		align-items: center;
		gap: 10px;
		padding: 8px 0;
		border-bottom: 1px solid var(--border);
	}
	.actions {
		display: flex;
		gap: 6px;
		align-items: center;
		flex: none;
	}
	.pill {
		display: inline-block;
		margin-left: 6px;
		font-size: 0.75rem;
		padding: 1px 7px;
		border-radius: 999px;
		border: 1px solid var(--border);
		color: var(--muted);
	}
	.small {
		font-size: 0.84rem;
	}
	.code-box {
		display: flex;
		align-items: baseline;
		gap: 12px;
		margin: 8px 0 12px;
	}
	.code {
		font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
		font-size: 1.8rem;
		font-weight: 700;
		letter-spacing: 0.12em;
	}
</style>
