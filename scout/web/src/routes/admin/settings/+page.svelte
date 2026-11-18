<!--
	Admin > Settings: sessions, connected devices (push, MOB-01), car app (AA-01), AI agents (AG-9), OAuth clients,
	client registration, AI cost, AI service and backups (admin only), basemap, drive in the background.
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { resolve } from '$app/paths';
	import AiService from '../../../lib/admin/AiService.svelte';
	import AiSpend from '../../../lib/admin/AiSpend.svelte';
	import Backups from '../../../lib/admin/Backups.svelte';
	import ClientRegistration from '../../../lib/admin/ClientRegistration.svelte';
	import InfoTip from '../../../lib/admin/InfoTip.svelte';
	import OAuthClients from '../../../lib/admin/OAuthClients.svelte';
	import { api, errorText } from '../../../lib/api';
	import CarSettings from '../../../lib/car/CarSettings.svelte';
	import DriveBackgroundSettings from '../../../lib/drive-background/DriveBackgroundSettings.svelte';
	import { date } from '../../../lib/format';
	import PushSettings from '../../../lib/push/PushSettings.svelte';
	import { getBasemapPref, setBasemapPref, type BasemapPref } from '../../../lib/prefs';
	import { session } from '../../../lib/session.svelte';

	interface SessionRow {
		id: number;
		device_label: string | null;
		created_at: string;
		last_seen_at: string;
		current: boolean;
	}

	let sessions = $state<SessionRow[]>([]);
	let sessionsError = $state('');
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

	function pickBasemap(v: BasemapPref) {
		basemap = v;
		setBasemapPref(v);
	}
</script>

<svelte:head><title>Settings · Admin · Scout Guide</title></svelte:head>

<main class="page">
	<h1 class="sr">Settings</h1>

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

	<AiSpend />

	<PushSettings />

	<!-- AA-01: the car code of the Android Auto app. -->
	<CarSettings />

	<!-- AG-2, AG-9, OPT-RESEARCH and M10: the pages of the AI agents. -->
	<section class="card" aria-labelledby="agents-h">
		<h2 id="agents-h">AI agents</h2>
		<ul class="links">
			<li><a href={resolve('/settings/candidates')}>Photo criteria</a></li>
			<li><a href={resolve('/settings/agents')}>Agent status</a></li>
			<li><a href={resolve('/settings/agents/research')}>Area research</a></li>
		</ul>
	</section>

	{#if session.user?.role === 'admin'}
		<OAuthClients />
		<ClientRegistration />
		<AiService />
		<!-- DB-BACKUP: the database backup job of the worker. -->
		<Backups />
	{/if}

	<section class="card" aria-labelledby="basemap-h">
		<h2 id="basemap-h">Basemap <InfoTip text="The change applies the next time the map opens." /></h2>
		<div class="seg" role="radiogroup" aria-label="Basemap">
			<label class="opt"><input type="radio" name="basemap" checked={basemap === 'auto'} onchange={() => pickBasemap('auto')} /> OpenFreeMap, local file as fallback</label>
			<label class="opt"><input type="radio" name="basemap" checked={basemap === 'local'} onchange={() => pickBasemap('local')} /> Local file only</label>
		</div>
	</section>

	<DriveBackgroundSettings />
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
	.links {
		list-style: none;
		padding: 0;
		margin: 0;
	}
	.links a {
		display: flex;
		align-items: center;
		min-height: var(--touch);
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
	.sr {
		position: absolute;
		width: 1px;
		height: 1px;
		overflow: hidden;
		clip-path: inset(50%);
	}
</style>
