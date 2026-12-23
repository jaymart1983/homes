<!--
	Profile > Authenticator (TOTP). One authenticator app at a time.
	Enrolled: the status "Enabled" and the button "Delete TOTP" (password and a current code).
	Not enrolled: the setup flow with the QR code (TotpEnroll).
-->
<script lang="ts">
	import { api, errorText } from '../api';
	import TotpEnroll from '../components/TotpEnroll.svelte';
	import { session, type User } from '../session.svelte';
	import InfoTip from './InfoTip.svelte';
	import Modal from './Modal.svelte';

	let asking = $state(false);
	let password = $state('');
	let code = $state('');
	let busy = $state(false);
	let error = $state('');

	const enrolled = $derived(session.user?.totp_enrolled ?? false);

	function close() {
		asking = false;
		password = '';
		code = '';
		error = '';
	}

	async function remove(e: SubmitEvent) {
		e.preventDefault();
		busy = true;
		error = '';
		try {
			const r = await api<{ user: User }>('/api/auth/totp/delete', {
				method: 'POST',
				body: { password, code: code.trim() },
				quiet401: true
			});
			close();
			session.signedIn(r.user);
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}
</script>

<section class="card" aria-labelledby="totp-h" data-testid="totp-section">
	<h2 id="totp-h">
		Authenticator (TOTP)
		<InfoTip
			text="One authenticator app at a time. To use a new app, delete TOTP first. Then set up the new app. The login and each AI app approval need a TOTP code."
		/>
	</h2>
	{#if enrolled}
		<div class="row">
			<span>Status: <strong data-testid="totp-status">Enabled</strong></span>
			<button class="danger" onclick={() => (asking = true)}>Delete TOTP</button>
		</div>
	{:else}
		<p>Status: <strong data-testid="totp-status">Not set up</strong></p>
		<h3>Set up authenticator app</h3>
		<TotpEnroll ondone={(u) => session.signedIn(u)} />
	{/if}
</section>

{#if asking}
	<Modal title="Delete TOTP" onclose={close}>
		<form onsubmit={remove}>
			<label for="td-pw">Current password</label>
			<input id="td-pw" type="password" autocomplete="current-password" bind:value={password} required />
			<label for="td-code">
				Current TOTP code
				<InfoTip text="The delete removes the authenticator app and the recovery codes. Your other sessions end. Then set up a new app." />
			</label>
			<input id="td-code" autocomplete="one-time-code" inputmode="numeric" bind:value={code} required />
			{#if error}<p class="error" role="alert">{error}</p>{/if}
			<div class="actions">
				<button type="button" onclick={close} disabled={busy}>Cancel</button>
				<button class="danger" disabled={busy}>Delete TOTP</button>
			</div>
		</form>
	</Modal>
{/if}

<style>
	.row {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		justify-content: space-between;
		gap: 12px;
	}
	button.danger {
		border-color: var(--danger);
		color: var(--danger);
	}
</style>
