<!-- Settings card of the background drive mode (OPT-DRIVE). The card shows nothing when the build switch is off. -->
<script lang="ts">
	import { onMount } from 'svelte';
	import { nativeDrive, type DriveNativeStatus } from './bridge';
	import {
		buildSwitchOn,
		getBackgroundPref,
		getLiveActivityPref,
		setBackgroundPref,
		setLiveActivityPref
	} from './switch';

	const shown = buildSwitchOn();
	const native = shown ? nativeDrive() : null;

	let background = $state(getBackgroundPref());
	let liveActivity = $state(getLiveActivityPref());
	let status = $state<DriveNativeStatus | null>(null);
	let statusError = $state('');

	onMount(async () => {
		if (!native) return;
		try {
			status = await native.status();
		} catch (err) {
			statusError = err instanceof Error ? err.message : 'The app did not give its status.';
		}
	});

	function pickBackground(on: boolean) {
		background = on;
		setBackgroundPref(on);
	}

	function pickLiveActivity(on: boolean) {
		liveActivity = on;
		setLiveActivityPref(on);
	}
</script>

{#if shown}
	<section class="card" aria-labelledby="drive-bg-h">
		<h2 id="drive-bg-h">Drive with me in the background</h2>
		{#if !native}
			<p class="muted small">This option needs the Scout iPhone app. The browser and the Home Screen app cannot use it.</p>
		{:else}
			<label class="opt">
				<input type="checkbox" checked={background} onchange={(e) => pickBackground(e.currentTarget.checked)} />
				Continue "Drive with me" when the screen is locked
			</label>
			<label class="opt">
				<input
					type="checkbox"
					checked={liveActivity}
					disabled={!background}
					onchange={(e) => pickLiveActivity(e.currentTarget.checked)}
				/>
				Show the nearest listings on the Lock Screen and in CarPlay
			</label>
			<p class="muted small">
				A passenger operates the phone. Read the Utah and Idaho phone-use laws before the first drive.
				The mode uses more battery.
			</p>
			{#if status}
				<ul class="muted small status">
					<li>App switch: {status.enabled ? 'on' : 'off'}</li>
					<li>Location permission: {status.location}</li>
					<li>Live Activities: {status.activitiesEnabled ? 'permitted' : 'not permitted'}</li>
					<li>Notifications: {status.notificationsEnabled ? 'permitted' : 'not permitted'}</li>
				</ul>
			{/if}
			{#if statusError}<p class="error" role="alert">{statusError}</p>{/if}
		{/if}
	</section>
{/if}

<style>
	.small {
		font-size: 0.85rem;
	}
	.status {
		padding-left: 18px;
		margin: 4px 0 0;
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
		flex: none;
		width: 20px;
		min-height: 20px;
		height: 20px;
	}
</style>
