<!--
	TOTP enroll: password, then the secret as text, then one code. The server returns new recovery codes once.
	The page shows no QR image. The user types or pastes the secret into the authenticator app.
-->
<script lang="ts">
	import { api, errorText } from '../api';
	import type { User } from '../session.svelte';

	interface Props {
		password?: string;
		ondone: (user: User) => void;
	}
	let { password = '', ondone }: Props = $props();

	let pw = $state('');
	let start = $state<{ secret: string; otpauth_uri: string; enroll_token: string } | null>(null);
	let code = $state('');
	let codes = $state<string[] | null>(null);
	let user = $state<User | null>(null);
	let busy = $state(false);
	let error = $state('');

	$effect.pre(() => {
		if (!pw && password) pw = password;
	});

	async function begin(e: SubmitEvent) {
		e.preventDefault();
		busy = true;
		error = '';
		try {
			start = await api('/api/auth/totp/enroll/start', { method: 'POST', body: { password: pw }, quiet401: true });
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function confirm(e: SubmitEvent) {
		e.preventDefault();
		if (!start) return;
		busy = true;
		error = '';
		try {
			const r = await api<{ user: User; recovery_codes: string[] }>('/api/auth/totp/enroll/confirm', {
				method: 'POST',
				body: { enroll_token: start.enroll_token, code: code.trim() },
				quiet401: true
			});
			pw = '';
			codes = r.recovery_codes;
			user = r.user;
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}
</script>

{#if codes && user}
	<div data-testid="recovery-codes">
		<p><strong>Save these recovery codes now.</strong> Each code works one time. The app does not show them again.</p>
		<ul class="codes mono">
			{#each codes as c (c)}<li>{c}</li>{/each}
		</ul>
		<button class="primary" onclick={() => ondone(user!)}>I saved the codes</button>
	</div>
{:else if start}
	<form onsubmit={confirm}>
		<p>Add this secret to the authenticator app (type: time based, 6 digits).</p>
		<p class="mono secret">{start.secret}</p>
		<label for="enroll-code">Code from the authenticator app</label>
		<input id="enroll-code" autocomplete="one-time-code" inputmode="numeric" bind:value={code} required />
		<p><button class="primary" disabled={busy}>Confirm</button></p>
	</form>
{:else}
	<form onsubmit={begin}>
		<label for="enroll-password">Password</label>
		<input id="enroll-password" type="password" autocomplete="current-password" bind:value={pw} required />
		<p><button class="primary" disabled={busy}>Start the setup</button></p>
	</form>
{/if}
{#if error}<p class="error" role="alert">{error}</p>{/if}

<style>
	.secret {
		font-size: 1.1rem;
		background: var(--surface-2);
		padding: 8px 12px;
		border-radius: var(--radius);
		user-select: all;
	}
	.codes {
		columns: 2;
		padding-left: 20px;
	}
</style>
