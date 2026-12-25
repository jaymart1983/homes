<!-- Login: Google OIDC (default in production), one-time 6-digit PWA code, optional local dev login, or legacy password + TOTP when Google is not configured. -->
<script lang="ts">
	import { onMount } from 'svelte';
	import { api, errorText } from '../api';
	import { session, type User } from '../session.svelte';
	import TotpEnroll from './TotpEnroll.svelte';

	type Step = 'password' | 'totp' | 'recovery' | 'enroll';
	let step = $state<Step>('password');
	let username = $state('');
	let password = $state('');
	let code = $state('');
	let deviceCode = $state('');
	let showDeviceCode = $state(false);
	let devEmail = $state('');
	let busy = $state(false);
	let error = $state('');
	let turnstileToken = $state('');
	let turnstileEl = $state<HTMLElement | null>(null);
	let turnstileWidgetId = $state<string | null>(null);

	interface TurnstileAPI {
		render: (
			container: HTMLElement,
			opts: {
				sitekey: string;
				theme?: 'auto' | 'light' | 'dark';
				callback?: (token: string) => void;
				'expired-callback'?: () => void;
				'error-callback'?: () => void;
			}
		) => string;
		remove?: (widgetId: string) => void;
	}

	const turnstileActive = $derived(
		Boolean(session.authConfig.turnstile_enabled && session.authConfig.turnstile_site_key)
	);

	const nextPath = $derived.by(() => {
		if (typeof window === 'undefined') return '/';
		const url = new URL(window.location.href);
		url.searchParams.delete('auth_error');
		if (url.pathname === '/' || url.pathname === '/login') {
			const inner = url.searchParams.get('next')?.trim() ?? '';
			if (inner.startsWith('/') && !inner.startsWith('//')) return inner;
		}
		return `${url.pathname}${url.search}` || '/';
	});

	const googleHref = $derived(`/auth/google/start?next=${encodeURIComponent(nextPath)}`);

	function renderTurnstile(apiObj: TurnstileAPI, el: HTMLElement, sitekey: string) {
		if (turnstileWidgetId) return;
		turnstileWidgetId = apiObj.render(el, {
			sitekey,
			theme: 'auto',
			callback: (tok: string) => {
				turnstileToken = tok;
				error = '';
			},
			'expired-callback': () => {
				turnstileToken = '';
			},
			'error-callback': () => {
				turnstileToken = '';
				error = 'Human verification failed to load. Please refresh and try again.';
			}
		});
	}

	$effect(() => {
		if (typeof window === 'undefined' || !turnstileActive || !turnstileEl) return;
		const sitekey = session.authConfig.turnstile_site_key ?? '';
		const container = turnstileEl;
		const win = window as Window & { turnstile?: TurnstileAPI };

		if (win.turnstile) {
			renderTurnstile(win.turnstile, container, sitekey);
			return;
		}

		const existing = document.querySelector<HTMLScriptElement>('script[data-mwap-turnstile="1"]');
		const onReady = () => {
			if (win.turnstile && container.isConnected) {
				renderTurnstile(win.turnstile, container, sitekey);
			}
		};
		if (existing) {
			existing.addEventListener('load', onReady, { once: true });
			return () => existing.removeEventListener('load', onReady);
		}

		const script = document.createElement('script');
		script.src = 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit';
		script.async = true;
		script.defer = true;
		script.dataset.mwapTurnstile = '1';
		script.addEventListener('load', onReady, { once: true });
		document.head.appendChild(script);
		return () => script.removeEventListener('load', onReady);
	});

	const AUTH_ERROR_MESSAGES: Record<string, string> = {
		state_expired: 'Your sign-in session expired or was already completed. Please sign in again.',
		nonce_failed: 'Sign-in verification could not be confirmed. Please try signing in again.',
		cancelled: 'Google sign-in was cancelled. You can try again below.',
		denied: 'Access denied: this Google account is not allowlisted for this app.',
		verify_failed: 'Google authentication could not be verified. Please try signing in again.'
	};

	function mapAllowlistedAuthError(code: string): string {
		const norm = code.trim().toLowerCase();
		return Object.prototype.hasOwnProperty.call(AUTH_ERROR_MESSAGES, norm) ? AUTH_ERROR_MESSAGES[norm] : '';
	}

	onMount(() => {
		const url = new URL(window.location.href);
		const authErr = url.searchParams.get('auth_error');
		if (authErr) {
			const mapped = mapAllowlistedAuthError(authErr);
			if (mapped) error = mapped;
			url.searchParams.delete('auth_error');
			const clean = `${url.pathname}${url.search}${url.hash}`;
			window.history.replaceState(null, '', clean || '/');
		}
		if (!session.authConfig.google_enabled && session.authConfig.password_enabled) {
			void session.loadAuthConfig();
		}
	});

	async function submitDeviceCode(e: SubmitEvent) {
		e.preventDefault();
		busy = true;
		error = '';
		try {
			const r = await api<{ user: User }>('/api/auth/device-code/redeem', {
				method: 'POST',
				body: { code: deviceCode.trim(), device_label: deviceLabel() },
				quiet401: true
			});
			deviceCode = '';
			session.signedIn(r.user);
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function submitDevLogin(e: SubmitEvent) {
		e.preventDefault();
		busy = true;
		error = '';
		try {
			const r = await api<{ user: User }>('/api/auth/dev-login', {
				method: 'POST',
				body: { email: devEmail.trim() || null },
				quiet401: true
			});
			session.signedIn(r.user);
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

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
		<div class="brand-head">
			<img class="brand-logo" src="/logo.svg" alt="" width="40" height="40" />
			<h1>Homes</h1>
		</div>

		{#if session.authConfig.google_enabled}
			<p class="muted intro">Sign in with your invited Google account.</p>
			{#if turnstileActive}
				<form method="POST" action="/auth/google/start" class="turnstile-form">
					<input type="hidden" name="next" value={nextPath} />
					<input type="hidden" name="cf-turnstile-response" value={turnstileToken} />
					<div class="turnstile-slot" bind:this={turnstileEl} data-testid="turnstile-widget"></div>
					<button type="submit" class="google-btn wide" disabled={!turnstileToken}>
						<svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true">
							<path fill="#4285F4" d="M17.64 9.2c0-.64-.06-1.25-.16-1.84H9v3.48h4.84a4.14 4.14 0 0 1-1.8 2.72v2.26h2.92c1.71-1.57 2.68-3.89 2.68-6.62z" />
							<path fill="#34A853" d="M9 18c2.43 0 4.47-.8 5.96-2.18l-2.92-2.26c-.81.54-1.84.86-3.04.86-2.34 0-4.33-1.58-5.04-3.71H.96v2.33A9 9 0 0 0 9 18z" />
							<path fill="#FBBC05" d="M3.96 10.71a5.41 5.41 0 0 1 0-3.42V4.96H.96a9 9 0 0 0 0 8.08l3-2.33z" />
							<path fill="#EA4335" d="M9 3.58c1.32 0 2.51.45 3.44 1.35l2.58-2.58C13.46.89 11.43 0 9 0A9 9 0 0 0 .96 4.96l3 2.33C4.67 5.16 6.66 3.58 9 3.58z" />
						</svg>
						<span>Sign in with Google</span>
					</button>
				</form>
			{:else}
				<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
				<a class="google-btn wide" href={googleHref}>
					<svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true">
						<path fill="#4285F4" d="M17.64 9.2c0-.64-.06-1.25-.16-1.84H9v3.48h4.84a4.14 4.14 0 0 1-1.8 2.72v2.26h2.92c1.71-1.57 2.68-3.89 2.68-6.62z" />
						<path fill="#34A853" d="M9 18c2.43 0 4.47-.8 5.96-2.18l-2.92-2.26c-.81.54-1.84.86-3.04.86-2.34 0-4.33-1.58-5.04-3.71H.96v2.33A9 9 0 0 0 9 18z" />
						<path fill="#FBBC05" d="M3.96 10.71a5.41 5.41 0 0 1 0-3.42V4.96H.96a9 9 0 0 0 0 8.08l3-2.33z" />
						<path fill="#EA4335" d="M9 3.58c1.32 0 2.51.45 3.44 1.35l2.58-2.58C13.46.89 11.43 0 9 0A9 9 0 0 0 .96 4.96l3 2.33C4.67 5.16 6.66 3.58 9 3.58z" />
					</svg>
					<span>Sign in with Google</span>
				</a>
			{/if}

			<div class="divider">
				<button type="button" class="link small" onclick={() => ((showDeviceCode = !showDeviceCode), (error = ''))}>
					{showDeviceCode ? 'Hide 6-digit Home Screen code' : 'Using Home Screen app? Enter 6-digit code'}
				</button>
			</div>

			{#if showDeviceCode}
				<form class="subform" onsubmit={submitDeviceCode}>
					<label for="device-code">6-digit code from Settings in your browser</label>
					<input
						id="device-code"
						inputmode="numeric"
						autocomplete="one-time-code"
						maxlength="8"
						placeholder="123456"
						bind:value={deviceCode}
						required
					/>
					<p><button class="primary wide" disabled={busy}>Sign in with code</button></p>
				</form>
			{/if}
		{:else if step === 'password'}
			<form onsubmit={submitPassword}>
				<label for="username">Email</label>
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

		{#if session.authConfig.dev_login_enabled}
			<form class="subform dev-box" onsubmit={submitDevLogin}>
				<label for="dev-email">Local dev login (optional email)</label>
				<input id="dev-email" type="email" placeholder="Default admin" bind:value={devEmail} />
				<p><button class="wide" disabled={busy}>Dev sign in</button></p>
			</form>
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
	.brand-head {
		display: flex;
		align-items: center;
		gap: 10px;
		margin-bottom: 10px;
	}
	.brand-head h1 {
		margin: 0;
	}
	.brand-logo {
		width: 40px;
		height: 40px;
		border-radius: 10px;
		flex: none;
	}
	.turnstile-form {
		display: flex;
		flex-direction: column;
		gap: 12px;
	}
	.turnstile-slot {
		min-height: 65px;
		display: flex;
		justify-content: center;
	}
	.google-btn:disabled {
		opacity: 0.6;
		cursor: not-allowed;
	}
	.intro {
		margin: 0 0 16px;
		font-size: 0.95rem;
	}
	.wide {
		width: 100%;
	}
	.google-btn {
		display: inline-flex;
		align-items: center;
		justify-content: center;
		gap: 10px;
		min-height: var(--touch);
		padding: 10px 16px;
		border-radius: 8px;
		border: 1px solid var(--border);
		background: var(--surface, #fff);
		color: var(--text);
		font-weight: 600;
		text-decoration: none;
		box-sizing: border-box;
	}
	.google-btn:hover {
		border-color: var(--accent);
	}
	.divider {
		margin-top: 16px;
		text-align: center;
	}
	.subform {
		margin-top: 12px;
		padding-top: 12px;
		border-top: 1px solid var(--border);
	}
	.dev-box {
		margin-top: 16px;
	}
	.link {
		border: none;
		background: none;
		color: var(--accent);
		padding: 0;
		cursor: pointer;
	}
	.small {
		font-size: 0.88rem;
	}
</style>
