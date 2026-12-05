<!--
	Two small banners on the map after login (owner, 2026-11-19). At most one banner shows in each app start.
	- Install: "Install app". Android and desktop Chrome get the install dialog of the browser.
	  iPhone Safari gets the hint "Tap Share, then Add to Home Screen". A dismissal stays on this device.
	- Push: "Get alerts on this phone?" with "Turn on". It shows only when push works here, the permission is
	  'default' and this device has no subscription. The tap gives the user gesture for the permission request.
	  "Not now" (×) stays for 14 days on this device. On an iPhone outside the Home Screen app, push does not
	  work. The install banner then shows in its place.
	The banners wait a moment after the start. Chrome sends its install event in this time.
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { airBubble } from '../air/bubble.svelte';
	import { api, errorText } from '../api';
	import { driveMode } from '../drive/driving.svelte';
	import { currentSubscription, enablePush, permission, pushSupport, shellApi, type PushConfig } from '../push/push';
	import { install } from './install.svelte';

	const SNOOZE_KEY = 'scout.push.prompt.snooze';
	const SNOOZE_MS = 14 * 24 * 3600 * 1000;
	const SETTLE_MS = 1500;

	let settled = $state(false);
	let pushReady = $state(false);
	// True after the person used or closed a banner. Then no other banner shows in this app start.
	let done = $state(false);
	let busy = $state(false);
	let error = $state('');
	let hint = $state(false);

	const which = $derived.by<'ios' | 'install' | 'push' | null>(() => {
		// The banner hides while Drive or the AiR chat uses the screen. It comes back after.
		if (!settled || done || driveMode.on || airBubble.open) return null;
		if (!install.dismissed && install.kind === 'ios') return 'ios';
		if (!install.dismissed && install.kind === 'prompt') return 'install';
		return pushReady ? 'push' : null;
	});

	function snoozed(): boolean {
		try {
			return Number(localStorage.getItem(SNOOZE_KEY) ?? 0) > Date.now();
		} catch {
			return false;
		}
	}

	async function checkPush(): Promise<boolean> {
		if (shellApi() || pushSupport() !== 'ok' || permission() !== 'default' || snoozed()) return false;
		if (await currentSubscription()) return false;
		const config = await api<PushConfig>('/api/push/config');
		return Boolean(config.public_key && config.provider_enabled);
	}

	onMount(() => {
		const timer = setTimeout(() => (settled = true), SETTLE_MS);
		checkPush()
			.then((ok) => (pushReady = ok))
			.catch(() => (pushReady = false));
		return () => clearTimeout(timer);
	});

	async function installNow() {
		done = true;
		try {
			await install.prompt();
		} catch {
			// The browser refused the dialog. The menu item "Install app" stays.
		}
	}

	function closeInstall() {
		install.dismiss();
		done = true;
	}

	async function turnOn() {
		busy = true;
		error = '';
		try {
			await enablePush();
			done = true;
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	function notNow() {
		try {
			localStorage.setItem(SNOOZE_KEY, String(Date.now() + SNOOZE_MS));
		} catch {
			// Storage can be off. The banner then shows again at the next start.
		}
		done = true;
	}
</script>

{#if which}
	<div class="dock">
		<div class="banner" role="region" aria-label={which === 'push' ? 'Alerts' : 'Install app'} data-testid="app-prompt" data-kind={which}>
			{#if which === 'push'}
				{#if error}
					<span class="text error" role="alert">{error}</span>
				{:else}
					<span class="text">Get alerts on this phone?</span>
					<button type="button" class="primary" disabled={busy} onclick={turnOn} data-testid="app-prompt-push">Turn on</button>
				{/if}
				<button type="button" class="x" aria-label="Not now" title="Not now" onclick={notNow} data-testid="app-prompt-close">×</button>
			{:else}
				<span class="text" data-tip={which === 'ios' ? 'Alerts on the iPhone need the app on the Home Screen.' : undefined}>Install app</span>
				{#if which === 'ios'}
					<button type="button" class="primary" aria-expanded={hint} onclick={() => (hint = !hint)} data-testid="app-prompt-install">How</button>
				{:else}
					<button type="button" class="primary" onclick={installNow} data-testid="app-prompt-install">Install</button>
				{/if}
				<button type="button" class="x" aria-label="Close" title="Close" onclick={closeInstall} data-testid="app-prompt-close">×</button>
				{#if hint}
					<p class="hint" role="status" data-testid="install-hint">Tap Share, then Add to Home Screen</p>
				{/if}
			{/if}
		</div>
	</div>
{/if}

<style>
	/* Bottom of the map, right of the AiR bubble (64 px at the left edge). The sheets and the bar (z 14 to 16)
	   stay above the banner. */
	.dock {
		position: fixed;
		z-index: 13;
		left: calc(84px + var(--safe-left));
		right: calc(8px + var(--safe-right));
		bottom: calc(18px + var(--safe-bottom));
		display: flex;
		justify-content: center;
		pointer-events: none;
	}
	/* Phone: the File strip uses the bottom 56 px (lib/files/FileStack.svelte). The banner sits above it. */
	@media (max-width: 799px) {
		.dock {
			bottom: calc(64px + var(--safe-bottom));
		}
	}
	.banner {
		position: relative;
		display: flex;
		align-items: center;
		gap: 6px;
		max-width: 100%;
		padding: 4px 4px 4px 12px;
		border: 1px solid var(--border);
		border-radius: 20px;
		background: var(--surface);
		box-shadow: var(--shadow);
		font-size: 0.85rem;
		pointer-events: auto;
	}
	.text {
		min-width: 0;
	}
	.text.error {
		color: var(--danger);
	}
	button {
		flex: none;
		min-height: 32px;
		padding: 0 12px;
		font-size: 0.85rem;
	}
	.x {
		width: 32px;
		padding: 0;
		border: 0;
		background: transparent;
		font-size: 1.1rem;
		line-height: 1;
	}
	/* A tooltip-style label above the banner. */
	.hint {
		position: absolute;
		right: 8px;
		bottom: calc(100% + 8px);
		margin: 0;
		padding: 6px 10px;
		border-radius: 8px;
		background: var(--text);
		color: var(--bg);
		font-size: 0.8rem;
		white-space: nowrap;
		box-shadow: var(--shadow);
	}
</style>
