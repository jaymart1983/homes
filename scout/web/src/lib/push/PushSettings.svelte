<!--
	Admin > Settings > Connected devices (PLAN.md section 9.4, MOB-01).
	A tap turns on push on this device. The list shows the push devices of the person, with no endpoint.
	M8b: in the iPhone app and the Android app, the tap asks the phone shell (window.scoutShell) for native push.
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { api, errorText } from '../api';
	import { date } from '../format';
	import { currentSubscription, disableLocalPush, enablePush, localDeviceId, permission, pushSupport, shellApi, type PushConfig, type PushDevice, type ShellPushState } from './push';

	let config = $state<PushConfig | null>(null);
	let devices = $state<PushDevice[]>([]);
	let support = $state(pushSupport());
	let perm = $state(permission());
	let hasLocal = $state(false);
	let busy = $state(false);
	let message = $state('');
	let error = $state('');
	// M8a: "Hide sender and subject" for mail notifications. Null means that the value is not loaded.
	let hideMail = $state<boolean | null>(null);
	// M8b: the phone shell. Null in a browser.
	const app = shellApi();
	let appState = $state<ShellPushState | null>(null);
	const APP_STATE_TEXT: Record<ShellPushState, string> = { granted: 'On', denied: 'Blocked', prompt: 'Off', unavailable: 'Not available' };

	async function turnOnApp() {
		if (!app) return;
		busy = true;
		error = '';
		message = '';
		try {
			appState = await app.enablePush();
			// The shell sends the device token to the server after the phone gives it.
			if (appState === 'granted') await new Promise((r) => setTimeout(r, 2000));
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
			await load();
		}
	}

	async function loadHide() {
		try {
			hideMail = (await api<{ hide_content: boolean }>('/api/mail/push-settings')).hide_content;
		} catch {
			hideMail = null;
		}
	}

	async function setHide(value: boolean) {
		error = '';
		try {
			hideMail = (await api<{ hide_content: boolean }>('/api/mail/push-settings', { method: 'PUT', body: { hide_content: value } })).hide_content;
		} catch (err) {
			error = errorText(err);
			await loadHide();
		}
	}

	async function load() {
		try {
			[config, devices] = await Promise.all([
				api<PushConfig>('/api/push/config'),
				api<{ subscriptions: PushDevice[] }>('/api/push/subscriptions').then((r) => r.subscriptions)
			]);
			const mine = localDeviceId();
			hasLocal = (await currentSubscription()) !== null && devices.some((d) => d.id === mine && !d.disabled_at);
		} catch (err) {
			error = errorText(err);
		}
	}

	onMount(() => {
		load();
		loadHide();
		app?.pushState().then((s) => (appState = s)).catch(() => (appState = 'unavailable'));
	});

	async function turnOn() {
		busy = true;
		error = '';
		message = '';
		try {
			await enablePush();
			message = 'Push is on for this device.';
		} catch (err) {
			error = errorText(err);
		} finally {
			perm = permission();
			busy = false;
			await load();
		}
	}

	async function remove(d: PushDevice) {
		error = '';
		try {
			await api(`/api/push/subscriptions/${d.id}`, { method: 'DELETE' });
			if (d.id === localDeviceId()) await disableLocalPush();
			await load();
		} catch (err) {
			error = errorText(err);
		}
	}

	async function test() {
		error = '';
		message = '';
		try {
			const r = await api<{ queued: number }>('/api/push/test', { method: 'POST' });
			message = r.queued
				? `The worker sends a test push to ${r.queued} device${r.queued === 1 ? '' : 's'} within 2 minutes.`
				: 'No test was queued. Wait one minute, or turn on push on a device first.';
		} catch (err) {
			error = errorText(err);
		}
	}

	function status(d: PushDevice): string {
		if (d.disabled_at) return `Off since ${date(d.disabled_at)}. Turn on push on the device again.`;
		if (d.last_success_at) return `Last push ${date(d.last_success_at)}.`;
		return 'No push sent yet.';
	}
</script>

<section class="card" aria-labelledby="push-h" data-testid="push-settings">
	<h2 id="push-h">Connected devices</h2>
	{#if app}
		<p>
			<button
				class="primary"
				onclick={turnOnApp}
				disabled={busy || appState === 'denied' || appState === 'unavailable'}
				title={appState === 'denied' ? 'Allow notifications for Scout Guide in the phone settings.' : undefined}
				data-testid="push-enable-app"
			>
				{appState === 'granted' ? 'Renew push' : 'Turn on push'}
			</button>
			{#if appState}<span class="muted small" data-testid="push-app-state">{APP_STATE_TEXT[appState]}</span>{/if}
		</p>
	{:else if support === 'needs-install'}
		<p data-testid="push-install-hint">
			On the iPhone, push works only in the Scout app on the Home Screen. In Safari, tap Share, then
			"Add to Home Screen". Open Scout from the Home Screen and come back to this page.
		</p>
	{:else if support === 'unsupported'}
		<p>This browser cannot receive push messages. Use Safari on the iPhone or Chrome on Android.</p>
	{:else if config && !config.public_key}
		<p>The server has no push key. The owner follows the runbook pwa-push.md.</p>
	{:else}
		<p>
			{#if perm === 'denied'}
				Notifications are blocked for Scout. Allow them in the phone settings.
			{:else if hasLocal && perm === 'granted'}
				Push is on for this device.
			{:else}
				A saved search with "Push" sends a message to this device.
			{/if}
		</p>
		<p>
			<button class="primary" onclick={turnOn} disabled={busy || perm === 'denied'} data-testid="push-enable">
				{hasLocal && perm === 'granted' ? 'Renew push on this device' : 'Turn on push on this device'}
			</button>
		</p>
	{/if}
	{#if !app && config && config.public_key && !config.provider_enabled}
		<p class="muted small">The worker sends no push now. The owner turns on the provider web-push.</p>
	{/if}

	{#if devices.length}
		<ul class="devices">
			{#each devices as d (d.id)}
				<li>
					<div>
						<strong>{d.device_label ?? 'Unknown device'}</strong>{d.id === localDeviceId() ? ' (this device)' : ''}
						<div class="muted small">{status(d)}</div>
					</div>
					<button onclick={() => remove(d)}>Remove</button>
				</li>
			{/each}
		</ul>
		<button onclick={test} data-testid="push-test">Send a test push</button>
	{/if}
	{#if hideMail !== null}
		<label class="hide" title="A mail notification then shows only “New mail”.">
			<input type="checkbox" checked={hideMail} onchange={(e) => setHide(e.currentTarget.checked)} data-testid="push-hide-mail" />
			Hide sender and subject
		</label>
	{/if}
	{#if message}<p role="status">{message}</p>{/if}
	{#if error}<p class="error" role="alert">{error}</p>{/if}
</section>

<style>
	.hide {
		display: flex;
		gap: 8px;
		align-items: center;
		margin-top: 8px;
	}
	.devices {
		list-style: none;
		padding: 0;
		margin: 0 0 8px;
	}
	.devices li {
		display: flex;
		justify-content: space-between;
		align-items: center;
		gap: 12px;
		padding: 8px 0;
		border-bottom: 1px solid var(--border);
	}
	.devices button {
		flex: none;
	}
	.small {
		font-size: 0.85rem;
	}
</style>
