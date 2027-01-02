<!--
	Web Push opt-in banner on the map after login.
	PWA install prompts are handled exclusively by the mobile-only (<= 768px) @mwap/ui PwaInstallBanner in +layout.svelte.
	"Get alerts on this phone?" shows only when push works here, permission is 'default', and this device has no subscription.
	"Not now" (×) stays for 14 days on this device.
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { airBubble } from '../air/bubble.svelte';
	import { api, errorText } from '../api';
	import { driveMode } from '../drive/driving.svelte';
	import { currentSubscription, enablePush, permission, pushSupport, type PushConfig } from '../push/push';

	const SNOOZE_KEY = 'scout.push.prompt.snooze';
	const SNOOZE_MS = 14 * 24 * 3600 * 1000;
	const SETTLE_MS = 1500;

	let settled = $state(false);
	let pushReady = $state(false);
	let done = $state(false);
	let busy = $state(false);
	let error = $state('');

	const showPush = $derived(settled && !done && !driveMode.on && !airBubble.open && pushReady);

	function snoozed(): boolean {
		try {
			return Number(localStorage.getItem(SNOOZE_KEY) ?? 0) > Date.now();
		} catch {
			return false;
		}
	}

	async function checkPush(): Promise<boolean> {
		if (pushSupport() !== 'ok' || permission() !== 'default' || snoozed()) return false;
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

{#if showPush}
	<div class="dock">
		<div class="banner" role="region" aria-label="Alerts" data-testid="app-prompt" data-kind="push">
			{#if error}
				<span class="text error" role="alert">{error}</span>
			{:else}
				<span class="text">Get alerts on this phone?</span>
				<button type="button" class="primary" disabled={busy} onclick={turnOn} data-testid="app-prompt-push">Turn on</button>
			{/if}
			<button type="button" class="x" aria-label="Not now" title="Not now" onclick={notNow} data-testid="app-prompt-close">×</button>
		</div>
	</div>
{/if}

<style>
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
		border: var(--card-border, 1px solid var(--border-subtle));
		border-radius: 20px;
		background: var(--surface-bg, var(--surface));
		box-shadow: var(--shadow-float, var(--shadow));
		backdrop-filter: blur(var(--surface-blur, 0px));
		-webkit-backdrop-filter: blur(var(--surface-blur, 0px));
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
</style>
