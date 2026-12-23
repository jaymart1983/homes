<!--
	Admin > Settings > Client registration (admin only, work package OAUTH-UI).
	The switch turns /register on for 15 minutes or less. An app that registers becomes a pending client.
	The admin approves or denies the pending client here. Each of them turns the registration off.
	Each value shows as Svelte text. A redirect URI stays plain text (no link).
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { api, errorText } from '../api';
	import InfoTip from './InfoTip.svelte';

	interface Pending {
		id: number;
		client_id: string;
		client_kind: string;
		kind_label: string;
		client_name: string | null;
		redirect_uris: string[];
		registered_at: string;
		registered_ip: string | null;
	}

	interface State {
		on: boolean;
		open_until: string | null;
		minutes: number;
		pending: Pending[];
	}

	const POLL_MS = 10_000;

	let reg = $state<State | null>(null);
	let busy = $state(false);
	let error = $state('');

	const help = $derived(
		`On: an app can register itself at /register. Use it only for an app that has no client ID. The new app waits here for your approval. The switch turns off by itself after ${reg?.minutes ?? 15} minutes if no app registers.`
	);

	function time(v: string | null): string {
		if (!v) return '';
		const d = new Date(v);
		return Number.isNaN(d.getTime()) ? v : d.toLocaleTimeString('en-US', { timeStyle: 'short' });
	}

	function details(p: Pending): string {
		return `${p.kind_label}. Client ID: ${p.client_id}. Registered ${time(p.registered_at)} from the address ${p.registered_ip ?? 'unknown'}.`;
	}

	async function load() {
		try {
			reg = await api<State>('/api/ai/registration');
			error = '';
		} catch (err) {
			error = errorText(err);
		}
	}

	onMount(() => {
		void load();
		// A registration can arrive at each moment while the switch is on.
		const timer = setInterval(() => {
			if (!busy && document.visibilityState === 'visible' && (reg?.on || reg?.pending.length)) void load();
		}, POLL_MS);
		return () => clearInterval(timer);
	});

	async function send(path: string, body?: unknown) {
		busy = true;
		error = '';
		try {
			reg = await api<State>(path, { method: 'POST', body });
		} catch (err) {
			error = errorText(err);
			await load();
		} finally {
			busy = false;
		}
	}
</script>

<section class="card" aria-labelledby="reg-h" data-testid="client-registration">
	<div class="header">
		<h2 id="reg-h">Client registration <InfoTip text={help} /></h2>
		<label class="switch" title={help}>
			<input
				type="checkbox"
				role="switch"
				aria-label="Client registration"
				checked={reg?.on ?? false}
				disabled={busy || !reg}
				onchange={(e) => send('/api/ai/registration', { on: e.currentTarget.checked })}
			/>
			<span>{reg?.on ? `On until ${time(reg.open_until)}` : 'Off'}</span>
		</label>
	</div>
	{#if reg?.pending.length}
		<h3>Pending</h3>
		<ul class="rows">
			{#each reg.pending as p (p.id)}
				<li data-testid="pending-client">
					<div class="main">
						<div class="head"><strong>{p.client_name ?? 'No name'}</strong> <InfoTip text={details(p)} /></div>
						{#each p.redirect_uris as uri (uri)}<div class="mono small">{uri}</div>{/each}
					</div>
					<div class="buttons">
						<button class="primary" disabled={busy} onclick={() => send(`/api/ai/registration/${p.id}/approve`)}>Approve</button>
						<button class="danger" disabled={busy} onclick={() => send(`/api/ai/registration/${p.id}/deny`)}>Deny</button>
					</div>
				</li>
			{/each}
		</ul>
	{/if}
	{#if error}<p class="error" role="alert">{error}</p>{/if}
</section>

<style>
	.header {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		justify-content: space-between;
		gap: 8px 12px;
	}
	.header h2 {
		margin: 0;
	}
	.switch {
		display: flex;
		align-items: center;
		gap: 8px;
		margin: 0;
		min-height: var(--touch);
		color: var(--text);
		font-size: 0.95rem;
	}
	.switch input {
		appearance: none;
		flex: none;
		width: 46px;
		height: 26px;
		min-height: 0;
		padding: 0;
		border-radius: 999px;
		border: 1px solid var(--border);
		background: var(--surface-2);
		position: relative;
		cursor: pointer;
	}
	.switch input::after {
		content: '';
		position: absolute;
		top: 2px;
		left: 2px;
		width: 20px;
		height: 20px;
		border-radius: 50%;
		background: var(--text-2);
		transition: transform 0.15s;
	}
	.switch input:checked {
		background: var(--accent);
		border-color: var(--accent);
	}
	.switch input:checked::after {
		transform: translateX(20px);
		background: var(--accent-text);
	}
	h3 {
		margin: 12px 0 4px;
		font-size: 1rem;
	}
	.rows {
		list-style: none;
		padding: 0;
		margin: 0;
	}
	.rows > li {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		justify-content: space-between;
		gap: 8px 12px;
		padding: 8px 0;
		border-top: 1px solid var(--border);
	}
	.main {
		flex: 1 1 200px;
		min-width: 0;
	}
	.head {
		display: flex;
		align-items: center;
		gap: 8px;
	}
	.buttons {
		display: flex;
		gap: 8px;
	}
	button.danger {
		border-color: var(--danger);
		color: var(--danger);
	}
	.small {
		font-size: 0.85rem;
	}
</style>
