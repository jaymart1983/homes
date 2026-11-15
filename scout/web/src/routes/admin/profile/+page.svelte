<!--
	Admin > Profile: the account, the password, the authenticator (TOTP), the connected AI apps
	and, for the admin only, the OAuth clients.
-->
<script lang="ts">
	import ConnectedApps from '../../../lib/admin/ConnectedApps.svelte';
	import InfoTip from '../../../lib/admin/InfoTip.svelte';
	import OAuthClients from '../../../lib/admin/OAuthClients.svelte';
	import TotpSection from '../../../lib/admin/TotpSection.svelte';
	import { api, errorText } from '../../../lib/api';
	import { session } from '../../../lib/session.svelte';

	let currentPw = $state('');
	let newPw = $state('');
	let pwMsg = $state('');
	let pwError = $state('');
	let appsRefresh = $state(0);

	const isAdmin = $derived(session.user?.role === 'admin');

	async function changePassword(e: SubmitEvent) {
		e.preventDefault();
		pwMsg = '';
		pwError = '';
		try {
			await api('/api/auth/password', {
				method: 'POST',
				body: { current_password: currentPw, new_password: newPw },
				quiet401: true
			});
			currentPw = '';
			newPw = '';
			pwMsg = 'Changed';
		} catch (err) {
			pwError = errorText(err);
		}
	}
</script>

<svelte:head><title>Profile · Admin · Scout Guide</title></svelte:head>

<main class="page">
	<h1 class="sr">Profile</h1>

	<section class="card" aria-labelledby="account-h">
		<h2 id="account-h">Account</h2>
		{#if session.user}
			<p>
				<strong>{session.user.display_name ?? session.user.username}</strong>
				<span class="muted">({session.user.username}, {session.user.role})</span>
			</p>
		{/if}
	</section>

	<section class="card" aria-labelledby="pw-h">
		<h2 id="pw-h">Password <InfoTip text="A password change ends your other sessions." /></h2>
		<form onsubmit={changePassword}>
			<label for="cur-pw">Current password</label>
			<input id="cur-pw" type="password" autocomplete="current-password" bind:value={currentPw} required />
			<label for="new-pw">New password</label>
			<input id="new-pw" type="password" autocomplete="new-password" bind:value={newPw} required />
			<p><button class="primary">Change the password</button></p>
		</form>
		{#if pwMsg}<p role="status">{pwMsg}</p>{/if}
		{#if pwError}<p class="error" role="alert">{pwError}</p>{/if}
	</section>

	<TotpSection />

	<ConnectedApps refresh={appsRefresh} />

	{#if isAdmin}
		<OAuthClients onchange={() => (appsRefresh += 1)} />
	{/if}
</main>

<style>
	.sr {
		position: absolute;
		width: 1px;
		height: 1px;
		overflow: hidden;
		clip-path: inset(50%);
	}
</style>
