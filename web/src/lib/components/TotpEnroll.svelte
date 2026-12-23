<!--
	TOTP enroll: password, then a QR code and the secret as text, then one code. The server returns new recovery codes once.
	The QR code is an inline SVG made in the browser from the otpauth URI. No request leaves the app.
-->
<script lang="ts">
	import { untrack } from 'svelte';
	import { encode } from 'uqr';
	import { api, errorText } from '../api';
	import type { User } from '../session.svelte';

	interface Props {
		password?: string;
		ondone: (user: User) => void;
	}
	let { password = '', ondone }: Props = $props();

	// Fill the password from the login step one time only, when the component starts.
	// No effect reads the field later, so a field that the user clears stays empty.
	let pw = $state(untrack(() => password));
	let start = $state<{ secret: string; otpauth_uri: string; enroll_token: string } | null>(null);
	let code = $state('');
	let codes = $state<string[] | null>(null);
	let user = $state<User | null>(null);
	let busy = $state(false);
	let error = $state('');

	// Quiet zone of 4 modules on each side, as the QR standard requires.
	const QUIET = 4;
	let qr = $derived.by(() => {
		if (!start) return null;
		const { size, data } = encode(start.otpauth_uri, { ecc: 'M', border: 0 });
		let d = '';
		for (let y = 0; y < size; y++) {
			for (let x = 0; x < size; x++) {
				if (data[y][x]) d += `M${x + QUIET} ${y + QUIET}h1v1h-1z`;
			}
		}
		return { box: size + 2 * QUIET, d };
	});
	// Groups of 4 characters are easier to type. Authenticator apps ignore the spaces.
	let secretGroups = $derived(start ? (start.secret.match(/.{1,4}/g) ?? []).join(' ') : '');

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
		<p>Scan this QR code with the authenticator app on your phone.</p>
		{#if qr}
			<svg class="qr" viewBox="0 0 {qr.box} {qr.box}" role="img" aria-label="QR code for the authenticator app" shape-rendering="crispEdges">
				<rect width={qr.box} height={qr.box} fill="#fff" />
				<path d={qr.d} fill="#000" />
			</svg>
		{/if}
		<details>
			<summary>Cannot scan? Type the setup key</summary>
			<p>Type: time based, 6 digits. The key has only the letters A to Z and the digits 2 to 7. It has no 0, 1, 8 or 9.</p>
			<p class="mono secret" data-testid="totp-secret">{secretGroups}</p>
		</details>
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
	.qr {
		display: block;
		width: min(240px, 100%);
		height: auto;
		margin: 8px 0 12px;
	}
	.codes {
		columns: 2;
		padding-left: 20px;
	}
</style>
