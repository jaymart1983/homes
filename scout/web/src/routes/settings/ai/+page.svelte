<!--
	Settings > AI connections (PLAN.md section 7.1, work package MCP-01).
	Each person sees the AI apps (Claude, Gemini, other MCP clients) that hold a token, and can revoke them.
	The admin also manages the OAuth clients: a manual Gemini client, a new bind window, disable and enable,
	and the short /register window.
	Each value shows as Svelte text. A redirect URI stays plain text (no link).
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { resolve } from '$app/paths';
	import { api, errorText } from '../../../lib/api';
	import { session } from '../../../lib/session.svelte';

	interface Connection {
		id: number;
		client_id: string;
		client_kind: string;
		kind_label: string;
		client_name: string | null;
		redirect_uris: string[];
		disabled: boolean;
		connected_at: string;
		last_used_at: string | null;
		refresh_expires_at: string | null;
		scopes: string[];
		read_only: boolean;
	}

	interface ClientRow {
		id: number;
		client_id: string;
		client_kind: string;
		kind_label: string;
		client_name: string | null;
		redirect_uris: string[];
		rotate_refresh: boolean;
		registration: 'cimd' | 'manual' | 'dcr';
		confidential: boolean;
		created_at: string;
		disabled_at: string | null;
		bind_until: string | null;
		users: { user: string; tokens: number }[];
	}

	interface RegisterWindow {
		id: number;
		open_until: string;
		max_clients: number;
		registered: number;
	}

	interface NewGemini {
		id: number;
		client_id: string;
		client_secret: string;
		bind_until: string;
	}

	const SCOPE_TEXT: Record<string, string> = {
		'scout:read': 'Read Scout data',
		'scout:write': 'Send summaries and corrections (send_to_scout)',
		'mail:read': 'Read the Scout mailbox'
	};
	const REGISTRATION_TEXT: Record<string, string> = {
		cimd: 'Published identity (CIMD)',
		manual: 'Manual client',
		dcr: 'Registered in a /register window'
	};

	let connections = $state<Connection[]>([]);
	let loaded = $state(false);
	let error = $state('');
	let message = $state('');
	let confirmId = $state<number | null>(null);
	let busy = $state(false);

	let clients = $state<ClientRow[]>([]);
	let windowRow = $state<RegisterWindow | null>(null);
	let adminError = $state('');
	let adminMessage = $state('');
	let geminiLabel = $state('');
	let geminiMinutes = $state(15);
	let newGemini = $state<NewGemini | null>(null);
	let windowMinutes = $state(10);

	const isAdmin = $derived(session.user?.role === 'admin');
	const mcpUrl = typeof location === 'undefined' ? '/mcp' : `${location.origin}/mcp`;

	function when(v: string | null): string {
		if (!v) return 'never';
		const d = new Date(v);
		return Number.isNaN(d.getTime()) ? v : d.toLocaleString('en-US', { dateStyle: 'medium', timeStyle: 'short' });
	}

	function appName(row: { client_name: string | null; kind_label: string }): string {
		return row.client_name ?? row.kind_label;
	}

	async function loadConnections() {
		error = '';
		try {
			connections = (await api<{ connections: Connection[] }>('/api/ai/connections')).connections;
		} catch (err) {
			error = errorText(err);
		} finally {
			loaded = true;
		}
	}

	async function loadClients() {
		if (!isAdmin) return;
		adminError = '';
		try {
			const r = await api<{ clients: ClientRow[]; register_window: RegisterWindow | null }>('/api/ai/clients');
			clients = r.clients;
			windowRow = r.register_window;
		} catch (err) {
			adminError = errorText(err);
		}
	}

	onMount(() => {
		void loadConnections();
	});

	// The session can load after the page mounts. Load the admin list when the admin role is known.
	$effect(() => {
		if (isAdmin) void loadClients();
	});

	async function revoke(c: Connection) {
		busy = true;
		error = '';
		message = '';
		try {
			const r = await api<{ removed_tokens: number }>(`/api/ai/connections/${c.id}/revoke`, { method: 'POST' });
			message = `${appName(c)} is disconnected. ${r.removed_tokens} token(s) removed. To use it again, connect it again in the app.`;
			confirmId = null;
			await loadConnections();
			await loadClients();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function adminCall(path: string, body: unknown, done: string) {
		busy = true;
		adminError = '';
		adminMessage = '';
		try {
			await api(path, { method: 'POST', body });
			adminMessage = done;
			await loadClients();
			await loadConnections();
		} catch (err) {
			adminError = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function addGemini(e: SubmitEvent) {
		e.preventDefault();
		busy = true;
		adminError = '';
		adminMessage = '';
		try {
			newGemini = await api<NewGemini>('/api/ai/clients/gemini', {
				method: 'POST',
				body: { label: geminiLabel, bind_minutes: geminiMinutes }
			});
			geminiLabel = '';
			await loadClients();
		} catch (err) {
			adminError = errorText(err);
		} finally {
			busy = false;
		}
	}
</script>

<svelte:head><title>AI connections · Scout Guide</title></svelte:head>

<main class="page">
	<p><a href={resolve('/settings')}>Settings</a></p>
	<h1>AI connections</h1>
	<p><a href={resolve('/settings/ai/mail')}>Mail for AI</a></p>

	<section class="card" aria-labelledby="mine-h">
		<h2 id="mine-h">Your connected AI apps</h2>
		<p class="muted small">
			These apps can use Scout with your account. Revoke removes each token of the app. The app must then ask for a new approval with
			your password and a TOTP code.
		</p>
		{#if !loaded}
			<p class="muted">Loading…</p>
		{:else if connections.length === 0}
			<p>No AI app is connected to your account.</p>
		{/if}
		<ul class="rows">
			{#each connections as c (c.id)}
				<li>
					<div class="head">
						<strong>{appName(c)}</strong>
						{#if appName(c) !== c.kind_label}<span class="badge">{c.kind_label}</span>{/if}
						{#if c.read_only}<span class="badge">Read only</span>{/if}
					</div>
					<div class="small muted">Redirect URI (full):</div>
					{#each c.redirect_uris as uri (uri)}<div class="mono small">{uri}</div>{/each}
					<ul class="scopes small">
						{#each c.scopes as s (s)}<li>{SCOPE_TEXT[s] ?? s}</li>{/each}
					</ul>
					<div class="small muted">Connected {when(c.connected_at)}. Last use {when(c.last_used_at)}.</div>
					{#if confirmId === c.id}
						<p class="note small">Revoke {appName(c)}? Each token of this app for your account is removed.</p>
						<div class="buttons">
							<button onclick={() => (confirmId = null)} disabled={busy}>Cancel</button>
							<button class="danger" onclick={() => revoke(c)} disabled={busy}>Revoke now</button>
						</div>
					{:else}
						<div class="buttons"><button onclick={() => (confirmId = c.id)}>Revoke</button></div>
					{/if}
				</li>
			{/each}
		</ul>
		{#if message}<p>{message}</p>{/if}
		{#if error}<p class="error" role="alert">{error}</p>{/if}
	</section>

	<section class="card" aria-labelledby="how-h">
		<h2 id="how-h">Connect an AI app</h2>
		<p class="small">Scout MCP address (type it with no slash at the end):</p>
		<p class="mono">{mcpUrl}</p>
		<ul class="small steps">
			<li>Claude: Settings, then Connectors, then "Add custom connector". Use Claude's published identity.</li>
			<li>Gemini: the admin makes a Gemini client below. Type its client ID and secret in "Advanced features".</li>
			<li>Each approval asks for your Scout password and a new TOTP code. Clear "Send summaries" for a read-only connection.</li>
		</ul>
	</section>

	{#if isAdmin}
		<section class="card" aria-labelledby="clients-h">
			<h2 id="clients-h">All OAuth clients (admin)</h2>
			<ul class="rows">
				{#each clients as c (c.id)}
					<li class:off={c.disabled_at}>
						<div class="head">
							<strong>{appName(c)}</strong>
							{#if appName(c) !== c.kind_label}<span class="badge">{c.kind_label}</span>{/if}
							<span class="badge">{REGISTRATION_TEXT[c.registration]}</span>
							{#if c.disabled_at}<span class="badge">Disabled</span>{/if}
						</div>
						<div class="mono small">{c.client_id}</div>
						{#if c.redirect_uris.length === 0}
							<div class="small">
								{c.bind_until ? `Waiting for the first connection until ${when(c.bind_until)}.` : 'No redirect URI. Open a new bind window.'}
							</div>
						{/if}
						{#each c.redirect_uris as uri (uri)}<div class="mono small">{uri}</div>{/each}
						<div class="small muted">
							{c.confidential ? 'Client secret (encrypted)' : 'No client secret'}. {c.rotate_refresh ? 'Refresh tokens rotate.' : 'No refresh rotation (Google).'}
							Made {when(c.created_at)}.
						</div>
						<div class="small">
							{#if c.users.length === 0}No live tokens.{:else}Live tokens: {c.users.map((u) => `${u.user} ${u.tokens}`).join(', ')}.{/if}
						</div>
						<div class="buttons">
							{#if c.client_kind === 'gemini' && c.registration === 'manual' && !c.disabled_at}
								<button
									disabled={busy}
									onclick={() => adminCall(`/api/ai/clients/${c.id}/rebind`, { bind_minutes: 15 }, 'The bind window is open for 15 minutes. The old tokens are revoked.')}
									>New bind window</button
								>
							{/if}
							{#if c.disabled_at}
								<button disabled={busy} onclick={() => adminCall(`/api/ai/clients/${c.id}/enable`, undefined, 'The client is enabled.')}>Enable</button>
							{:else}
								<button
									class="danger"
									disabled={busy}
									onclick={() => adminCall(`/api/ai/clients/${c.id}/disable`, undefined, 'The client is disabled. Its tokens are revoked.')}
									>Disable</button
								>
							{/if}
						</div>
					</li>
				{/each}
			</ul>
			{#if adminMessage}<p>{adminMessage}</p>{/if}
			{#if adminError}<p class="error" role="alert">{adminError}</p>{/if}
		</section>

		<section class="card" aria-labelledby="gemini-h">
			<h2 id="gemini-h">Add a Gemini client (admin)</h2>
			<p class="small muted">
				Make one client for each Google account. Scout shows the secret one time only. Give it to the person on the screen or on paper.
				Do not send it by mail or chat.
			</p>
			{#if newGemini}
				<div class="note">
					<p><strong>Copy these values now.</strong> Scout stores the secret encrypted and cannot show it again.</p>
					<label for="g-id">Client ID</label>
					<input id="g-id" class="mono" readonly value={newGemini.client_id} />
					<label for="g-secret">Client secret</label>
					<input id="g-secret" class="mono" readonly value={newGemini.client_secret} />
					<p class="small">Connect Gemini before {when(newGemini.bind_until)}. Then the redirect URI is fixed.</p>
					<button onclick={() => (newGemini = null)}>I saved the values</button>
				</div>
			{:else}
				<form onsubmit={addGemini}>
					<label for="g-label">Label (for example the person name)</label>
					<input id="g-label" maxlength="40" bind:value={geminiLabel} required />
					<label for="g-min">Minutes for the first connection</label>
					<input id="g-min" type="number" min="1" max="60" bind:value={geminiMinutes} />
					<p><button class="primary" disabled={busy}>Make the Gemini client</button></p>
				</form>
			{/if}
		</section>

		<section class="card" aria-labelledby="reg-h">
			<h2 id="reg-h">Client registration window (admin)</h2>
			<p class="small muted">
				/register is closed. Claude uses its published identity and Gemini uses a manual client. Open the window only when an app
				needs to register itself. The window accepts one app.
			</p>
			{#if windowRow}
				<p>Open until {when(windowRow.open_until)}. Registered: {windowRow.registered} of {windowRow.max_clients}.</p>
				<button disabled={busy} onclick={() => adminCall('/api/ai/register-window/close', undefined, '/register is closed.')}>Close now</button>
			{:else}
				<p>Closed.</p>
				<label for="w-min">Minutes (10 or fewer)</label>
				<input id="w-min" type="number" min="1" max="10" bind:value={windowMinutes} />
				<p>
					<button
						disabled={busy}
						onclick={() => adminCall('/api/ai/register-window', { minutes: windowMinutes, max_clients: 1 }, `/register is open for ${windowMinutes} minutes.`)}
						>Open for one app</button
					>
				</p>
			{/if}
		</section>
	{/if}
</main>

<style>
	.rows {
		list-style: none;
		padding: 0;
		margin: 0 0 8px;
	}
	.rows > li {
		padding: 12px 0;
		border-bottom: 1px solid var(--border);
		display: flex;
		flex-direction: column;
		gap: 4px;
	}
	.rows > li.off {
		opacity: 0.7;
	}
	.head {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 8px;
	}
	.badge {
		font-size: 0.75rem;
		padding: 2px 8px;
		border-radius: 999px;
		border: 1px solid var(--border);
		color: var(--text-2);
	}
	.scopes,
	.steps {
		margin: 4px 0;
		padding-left: 20px;
	}
	.buttons {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
		margin-top: 6px;
	}
	button.danger {
		border-color: var(--danger);
		color: var(--danger);
	}
	.small {
		font-size: 0.85rem;
	}
</style>
