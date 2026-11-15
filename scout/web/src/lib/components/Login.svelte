<!-- Login: password, then TOTP or a recovery code. A user with no TOTP enrolls here first. -->
<script lang="ts">
	import { api, errorText } from '../api';
	import { session, type User } from '../session.svelte';
	import TotpEnroll from './TotpEnroll.svelte';

	type Step = 'password' | 'totp' | 'recovery' | 'enroll';
	let step = $state<Step>('password');
	let username = $state('');
	let password = $state('');
	let code = $state('');
	let busy = $state(false);
	let error = $state('');

	async function submitPassword(e: SubmitEvent) {
		e.preventDefault();
		busy = true;
		error = '';
		try {
			const r = await api<{ next: 'totp' | 'enroll' }>('/api/auth/login', {
				method: 'POST',
				body: { username, password, device_label: deviceLabel() },
				quiet401: true
			});
			step = r.next;
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function submitCode(e: SubmitEvent) {
		e.preventDefault();
		busy = true;
		error = '';
		try {
			const path = step === 'recovery' ? '/api/auth/recovery' : '/api/auth/totp';
			const r = await api<{ user: User }>(path, { method: 'POST', body: { code: code.trim() }, quiet401: true });
			password = '';
			session.signedIn(r.user);
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	function deviceLabel(): string {
		const ua = navigator.userAgent;
		if (/iPhone/.test(ua)) return 'iPhone';
		if (/Android/.test(ua)) return 'Android phone';
		if (/Mac/.test(ua)) return 'Mac';
		if (/Windows/.test(ua)) return 'Windows computer';
		return 'Browser';
	}
</script>

<main class="login">
	<div class="card">
		<h1>Scout Guide</h1>
		{#if step === 'password'}
			<form onsubmit={submitPassword}>
				<label for="username">User name</label>
				<input id="username" autocomplete="username" autocapitalize="none" bind:value={username} required />
				<label for="password">Password</label>
				<input id="password" type="password" autocomplete="current-password" bind:value={password} required />
				<p><button class="primary wide" disabled={busy}>Log in</button></p>
			</form>
		{:else if step === 'totp' || step === 'recovery'}
			<form onsubmit={submitCode}>
				<label for="code">{step === 'totp' ? 'Code from the authenticator app' : 'Recovery code'}</label>
				<input
					id="code"
					autocomplete="one-time-code"
					inputmode={step === 'totp' ? 'numeric' : 'text'}
					bind:value={code}
					required
				/>
				<p><button class="primary wide" disabled={busy}>Continue</button></p>
			</form>
			<button class="link" onclick={() => ((step = step === 'totp' ? 'recovery' : 'totp'), (code = ''))}>
				{step === 'totp' ? 'Use a recovery code' : 'Use the authenticator code'}
			</button>
		{:else}
			<p class="muted">Your account has no authenticator app yet. Set it up to continue.</p>
			<TotpEnroll {password} ondone={(user) => session.signedIn(user)} />
		{/if}
		{#if error}<p class="error" role="alert">{error}</p>{/if}
	</div>
</main>

<style>
	.login {
		min-height: 100%;
		display: grid;
		place-items: center;
		padding: calc(16px + var(--safe-top)) 16px calc(16px + var(--safe-bottom));
	}
	.card {
		width: 100%;
		max-width: 380px;
	}
	.wide {
		width: 100%;
	}
	.link {
		border: none;
		background: none;
		color: var(--accent);
		padding: 0;
	}
</style>
