<!-- Settings: account, authenticator (TOTP), sessions, devices and push (MOB-01), theme, basemap. -->
<script lang="ts">
	import { onMount } from 'svelte';
	import { resolve } from '$app/paths';
	import { api, errorText } from '../../lib/api';
	import CarSettings from '../../lib/car/CarSettings.svelte';
	import TotpEnroll from '../../lib/components/TotpEnroll.svelte';
	import { date } from '../../lib/format';
	import PushSettings from '../../lib/push/PushSettings.svelte';
	import { disableShellPush } from '../../lib/push/push';
	import { getBasemapPref, setBasemapPref, type BasemapPref, type ThemePref } from '../../lib/prefs';
	import { session } from '../../lib/session.svelte';
	import { theme } from '../../lib/theme.svelte';

	interface SessionRow {
		id: number;
		device_label: string | null;
		created_at: string;
		last_seen_at: string;
		current: boolean;
	}

	let sessions = $state<SessionRow[]>([]);
	let sessionsError = $state('');
	let currentPw = $state('');
	let newPw = $state('');
	let pwMsg = $state('');
	let pwError = $state('');
	let reenroll = $state(false);
	let basemap = $state<BasemapPref>(getBasemapPref());

	async function loadSessions() {
		try {
			sessions = (await api<{ sessions: SessionRow[] }>('/api/auth/sessions')).sessions;
		} catch (err) {
			sessionsError = errorText(err);
		}
	}

	onMount(loadSessions);

	async function revoke(s: SessionRow) {
		try {
			await api(`/api/auth/sessions/${s.id}/revoke`, { method: 'POST' });
			if (s.current) session.signedOut();
			else await loadSessions();
		} catch (err) {
			sessionsError = errorText(err);
		}
	}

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
			pwMsg = 'The password changed. Your other sessions ended.';
			await loadSessions();
		} catch (err) {
			pwError = errorText(err);
		}
	}

	async function logout() {
		try {
			// MOB-02: in the phone app, remove the push target of this phone while the session exists.
			await disableShellPush();
			await api('/api/auth/logout', { method: 'POST' });
		} finally {
			session.signedOut();
		}
	}

	function pickTheme(v: ThemePref) {
		theme.set(v);
	}

	function pickBasemap(v: BasemapPref) {
		basemap = v;
		setBasemapPref(v);
	}
</script>

<svelte:head><title>Settings · Scout Guide</title></svelte:head>

<main class="page">
	<h1>Settings</h1>

	<section class="card" aria-labelledby="account-h">
		<h2 id="account-h">Account</h2>
		{#if session.user}
			<p>
				<strong>{session.user.display_name ?? session.user.username}</strong>
				<span class="muted">({session.user.username}, {session.user.role})</span>
			</p>
		{/if}
		<form onsubmit={changePassword}>
			<label for="cur-pw">Current password</label>
			<input id="cur-pw" type="password" autocomplete="current-password" bind:value={currentPw} required />
			<label for="new-pw">New password</label>
			<input id="new-pw" type="password" autocomplete="new-password" bind:value={newPw} required />
			<p><button class="primary">Change the password</button></p>
		</form>
		{#if pwMsg}<p>{pwMsg}</p>{/if}
		{#if pwError}<p class="error" role="alert">{pwError}</p>{/if}
		<button onclick={logout}>Log out</button>
	</section>

	<section class="card" aria-labelledby="totp-h">
		<h2 id="totp-h">Authenticator (TOTP)</h2>
		<p>Status: {session.user?.totp_enrolled ? 'set up' : 'not set up'}</p>
		{#if reenroll}
			<p class="muted">A new setup replaces the old secret and the old recovery codes. Your other sessions end.</p>
			<TotpEnroll ondone={(u) => ((reenroll = false), session.signedIn(u), loadSessions())} />
			<button onclick={() => (reenroll = false)}>Cancel</button>
		{:else}
			<button onclick={() => (reenroll = true)}>Set up a new authenticator</button>
		{/if}
	</section>

	<section class="card" aria-labelledby="sessions-h">
		<h2 id="sessions-h">Sessions</h2>
		<ul class="sessions">
			{#each sessions as s (s.id)}
				<li>
					<div>
						<strong>{s.device_label ?? 'Unknown device'}</strong>{s.current ? ' (this device)' : ''}
						<div class="muted small">Started {date(s.created_at)}. Last use {date(s.last_seen_at)}.</div>
					</div>
					<button onclick={() => revoke(s)}>{s.current ? 'Log out' : 'End'}</button>
				</li>
			{/each}
		</ul>
		{#if sessionsError}<p class="error" role="alert">{sessionsError}</p>{/if}
	</section>

	<PushSettings />

	<!-- AA-01: the car code of the Android Auto app. -->
	<CarSettings />

	<section class="card" aria-labelledby="candidates-h">
		<h2 id="candidates-h">Candidate search</h2>
		<p class="muted">The photo criteria of the candidate agent for each saved search.</p>
		<a href={resolve('/settings/candidates')}>Edit the photo criteria</a>
		<!-- AG-9: queue, last run and the "Wrong" share of each criterion. -->
		<p><a href={resolve('/settings/agents')}>AI agent status</a></p>
	</section>

	<section class="card" aria-labelledby="ai-h">
		<h2 id="ai-h">AI connections</h2>
		<p class="muted small">Claude and Gemini apps that can use Scout with your account. Revoke an app here.</p>
		<a href={resolve('/settings/ai')}>Open AI connections</a>
	</section>

	<section class="card" aria-labelledby="theme-h">
		<h2 id="theme-h">Theme</h2>
		<div class="seg" role="radiogroup" aria-label="Theme">
			{#each [['system', 'System'], ['light', 'Light'], ['dark', 'Dark']] as const as [v, text] (v)}
				<label class="opt"><input type="radio" name="theme" checked={theme.pref === v} onchange={() => pickTheme(v)} /> {text}</label>
			{/each}
		</div>
	</section>

	<section class="card" aria-labelledby="basemap-h">
		<h2 id="basemap-h">Basemap</h2>
		<div class="seg" role="radiogroup" aria-label="Basemap">
			<label class="opt"><input type="radio" name="basemap" checked={basemap === 'auto'} onchange={() => pickBasemap('auto')} /> OpenFreeMap, local file as fallback</label>
			<label class="opt"><input type="radio" name="basemap" checked={basemap === 'local'} onchange={() => pickBasemap('local')} /> Local file only</label>
		</div>
		<p class="muted small">The change applies the next time the map opens.</p>
	</section>
</main>

<style>
	.sessions {
		list-style: none;
		padding: 0;
		margin: 0 0 8px;
	}
	.sessions li {
		display: flex;
		justify-content: space-between;
		align-items: center;
		gap: 12px;
		padding: 8px 0;
		border-bottom: 1px solid var(--border);
	}
	.sessions button {
		flex: none;
	}
	.small {
		font-size: 0.85rem;
	}
	.seg {
		display: flex;
		flex-direction: column;
	}
	.opt {
		display: flex;
		align-items: center;
		gap: 10px;
		min-height: var(--touch);
		margin: 0;
		color: var(--text);
		font-size: 1rem;
	}
	.opt input {
		width: 20px;
		min-height: 20px;
		height: 20px;
	}
</style>
