<!--
	Admin > Settings > OAuth Clients (admin only, PLAN.md section 7.1, work package OAUTH-UI).
	The header shows the MCP address. Each row shows the name, the status and the last use.
	The admin adds a generic client (name only) and sees its client ID and secret one time.
	The first connection of the client sets its redirect URI and its kind.
	The row menu: Reset secret, Rename, Revoke access, Disable or Enable, Delete.
	The Claude row (CIMD, public, no secret) has Revoke access and Disable or Enable only.
	Each value shows as Svelte text. A redirect URI stays plain text (no link).
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { api, errorText } from '../api';
	import CopyButton from './CopyButton.svelte';
	import InfoTip from './InfoTip.svelte';
	import Menu, { type MenuItem } from './Menu.svelte';
	import Modal from './Modal.svelte';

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
		last_used_at: string | null;
		users: { user: string; tokens: number }[];
	}

	/** The values that Scout shows one time after an add or a secret reset. */
	interface Shown {
		title: string;
		client_id: string;
		client_secret: string | null;
	}

	type Ask = { action: 'reset' | 'delete' | 'rename' | 'revoke' | 'disable'; row: ClientRow };

	const CLAUDE_TIP = "Claude uses PKCE and needs no secret. To use a secret, add a client and type its ID and secret in Claude's advanced settings.";
	const MCP_TIP =
		'Type this address in the AI app, with no slash at the end. Claude: Settings, Connectors, Add custom connector. Gemini: type the client ID and the secret of an OAuth client in Advanced features.';
	const ADD_TIP = 'Scout shows the client ID and the secret one time. The first connection of the app sets its redirect URI.';

	let clients = $state<ClientRow[]>([]);
	let loaded = $state(false);
	let error = $state('');
	let busy = $state(false);

	let adding = $state(false);
	let newName = $state('');
	let dialogError = $state('');
	let ask = $state<Ask | null>(null);
	let renameTo = $state('');
	let shown = $state<Shown | null>(null);

	const mcpUrl = typeof location === 'undefined' ? '/mcp' : `${location.origin}/mcp`;

	function when(v: string | null): string {
		if (!v) return 'never';
		const d = new Date(v);
		return Number.isNaN(d.getTime()) ? v : d.toLocaleString('en-US', { dateStyle: 'medium', timeStyle: 'short' });
	}

	function nameOf(row: ClientRow): string {
		return row.client_name ?? row.kind_label;
	}

	function pinned(row: ClientRow): boolean {
		return row.registration === 'cimd';
	}

	function statusOf(row: ClientRow): 'Connected' | 'Not connected' | 'Disabled' {
		if (row.disabled_at) return 'Disabled';
		return row.users.length ? 'Connected' : 'Not connected';
	}

	function details(row: ClientRow): string {
		const uri = row.redirect_uris.length ? row.redirect_uris.join(', ') : 'none yet';
		const tokens = row.users.length ? row.users.map((u) => `${u.user} ${u.tokens}`).join(', ') : 'none';
		return `${row.kind_label}. Redirect URI: ${uri}. ${row.confidential ? 'Has a secret.' : 'No secret.'} Live tokens: ${tokens}. Made ${when(row.created_at)}.`;
	}

	async function load() {
		try {
			clients = (await api<{ clients: ClientRow[] }>('/api/ai/clients')).clients;
			error = '';
		} catch (err) {
			error = errorText(err);
		} finally {
			loaded = true;
		}
	}

	onMount(load);

	/** Run one change. Show an error in the open dialog. Load the list again after a change. */
	async function change<T>(run: () => Promise<T>): Promise<T | undefined> {
		busy = true;
		dialogError = '';
		error = '';
		try {
			const result = await run();
			await load();
			return result;
		} catch (err) {
			if (adding || ask) dialogError = errorText(err);
			else error = errorText(err);
			return undefined;
		} finally {
			busy = false;
		}
	}

	function openAdd() {
		newName = '';
		dialogError = '';
		adding = true;
	}

	async function add(e: SubmitEvent) {
		e.preventDefault();
		const made = await change(() =>
			api<{ client_id: string; client_secret: string | null }>('/api/ai/clients', { method: 'POST', body: { name: newName } })
		);
		if (!made) return;
		const title = newName.trim();
		adding = false;
		shown = { title, client_id: made.client_id, client_secret: made.client_secret };
	}

	async function resetSecret(row: ClientRow) {
		const done = await change(() => api<{ client_id: string; client_secret: string }>(`/api/ai/clients/${row.id}/secret`, { method: 'POST' }));
		if (!done) return;
		ask = null;
		shown = { title: nameOf(row), client_id: done.client_id, client_secret: done.client_secret };
	}

	async function rename(e: SubmitEvent, row: ClientRow) {
		e.preventDefault();
		const done = await change(() => api(`/api/ai/clients/${row.id}`, { method: 'PATCH', body: { name: renameTo } }));
		if (done) ask = null;
	}

	/** Run a POST or a DELETE from a confirm dialog. Close the dialog on success. */
	async function confirmed(path: string, method = 'POST') {
		const done = await change(() => api(path, { method }));
		if (done) ask = null;
	}

	function open(action: Ask['action'], row: ClientRow) {
		dialogError = '';
		renameTo = nameOf(row);
		ask = { action, row };
	}

	function menu(row: ClientRow): MenuItem[] {
		const items: MenuItem[] = [];
		// A client with a published identity (Claude) and a public client have no secret.
		if (row.confidential && !pinned(row)) items.push({ label: 'Reset secret', run: () => open('reset', row) });
		if (!pinned(row)) items.push({ label: 'Rename', run: () => open('rename', row) });
		items.push({ label: 'Revoke access', run: () => open('revoke', row) });
		if (row.disabled_at) {
			items.push({ label: 'Enable', run: () => void change(() => api(`/api/ai/clients/${row.id}/enable`, { method: 'POST' })) });
		} else {
			items.push({ label: 'Disable', run: () => open('disable', row) });
		}
		if (!pinned(row)) items.push({ label: 'Delete', danger: true, run: () => open('delete', row) });
		return items;
	}
</script>

<section class="card" aria-labelledby="clients-h" data-testid="oauth-clients">
	<div class="header">
		<h2 id="clients-h">
			OAuth Clients
			<InfoTip text="A client ID and a secret let one AI app connect to Scout. Revoke access, disable or delete a client to stop the app." />
		</h2>
		<button class="primary" onclick={openAdd}>Add</button>
	</div>
	<div class="mcp">
		<span class="muted small">MCP address <InfoTip text={MCP_TIP} /></span>
		<span class="pair">
			<span class="mono small value">{mcpUrl}</span>
			<CopyButton value={mcpUrl} label="Copy the MCP address" />
		</span>
	</div>
	{#if loaded && clients.length === 0 && !error}<p class="muted">None</p>{/if}
	<ul class="rows">
		{#each clients as c (c.id)}
			{@const st = statusOf(c)}
			<li class:off={c.disabled_at} data-testid="oauth-client">
				<div class="main">
					<div class="head">
						<strong>{nameOf(c)}</strong>
						<span class="badge" class:on={st === 'Connected'} data-testid="client-status">{st}</span>
						{#if pinned(c)}<span class="badge">No secret</span> <InfoTip text={CLAUDE_TIP} />{/if}
						<InfoTip text={details(c)} />
					</div>
					<div class="small muted">Last use {when(c.last_used_at)}</div>
					<div class="idrow">
						<span class="mono small id">{c.client_id}</span>
						<CopyButton value={c.client_id} label="Copy the client ID" />
					</div>
				</div>
				<Menu label={`Actions for ${nameOf(c)}`} items={menu(c)} buttonClass="kebab"><span aria-hidden="true">⋮</span></Menu>
			</li>
		{/each}
	</ul>
	{#if error}<p class="error" role="alert">{error}</p>{/if}
</section>

{#if adding}
	<Modal title="Add OAuth client" onclose={() => (adding = false)}>
		<form onsubmit={add}>
			<label for="oc-name">Name <InfoTip text={ADD_TIP} /></label>
			<input id="oc-name" maxlength="60" bind:value={newName} required />
			{#if dialogError}<p class="error" role="alert">{dialogError}</p>{/if}
			<div class="actions">
				<button type="button" onclick={() => (adding = false)} disabled={busy}>Cancel</button>
				<button class="primary" disabled={busy}>Add</button>
			</div>
		</form>
	</Modal>
{/if}

{#if ask}
	{@const row = ask.row}
	{#if ask.action === 'rename'}
		<Modal title="Rename client" onclose={() => (ask = null)}>
			<form onsubmit={(e) => rename(e, row)}>
				<label for="oc-rename">Name</label>
				<input id="oc-rename" maxlength="60" bind:value={renameTo} required />
				{#if dialogError}<p class="error" role="alert">{dialogError}</p>{/if}
				<div class="actions">
					<button type="button" onclick={() => (ask = null)} disabled={busy}>Cancel</button>
					<button class="primary" disabled={busy}>Rename</button>
				</div>
			</form>
		</Modal>
	{:else if ask.action === 'reset'}
		<Modal title={`Reset the secret of ${nameOf(row)}?`} onclose={() => (ask = null)}>
			<p class="small">The old secret and the tokens stop now. The app must connect again.</p>
			{#if dialogError}<p class="error" role="alert">{dialogError}</p>{/if}
			<div class="actions">
				<button type="button" onclick={() => (ask = null)} disabled={busy}>Cancel</button>
				<button class="danger" onclick={() => resetSecret(row)} disabled={busy}>Reset secret</button>
			</div>
		</Modal>
	{:else if ask.action === 'revoke'}
		<Modal title={`Revoke access of ${nameOf(row)}?`} onclose={() => (ask = null)}>
			<p class="small">Each token of this app stops now. The app must connect again.</p>
			{#if dialogError}<p class="error" role="alert">{dialogError}</p>{/if}
			<div class="actions">
				<button type="button" onclick={() => (ask = null)} disabled={busy}>Cancel</button>
				<button class="danger" onclick={() => confirmed(`/api/ai/clients/${row.id}/revoke`)} disabled={busy}>Revoke access</button>
			</div>
		</Modal>
	{:else if ask.action === 'disable'}
		<Modal title={`Disable ${nameOf(row)}?`} onclose={() => (ask = null)}>
			<p class="small">Each token of this app stops now. The app cannot connect until you enable it.</p>
			{#if dialogError}<p class="error" role="alert">{dialogError}</p>{/if}
			<div class="actions">
				<button type="button" onclick={() => (ask = null)} disabled={busy}>Cancel</button>
				<button class="danger" onclick={() => confirmed(`/api/ai/clients/${row.id}/disable`)} disabled={busy}>Disable</button>
			</div>
		</Modal>
	{:else}
		<Modal title={`Delete ${nameOf(row)}?`} onclose={() => (ask = null)}>
			<p class="small">The client ID, the secret and the tokens stop now. This cannot be undone.</p>
			{#if dialogError}<p class="error" role="alert">{dialogError}</p>{/if}
			<div class="actions">
				<button type="button" onclick={() => (ask = null)} disabled={busy}>Cancel</button>
				<button class="danger" onclick={() => confirmed(`/api/ai/clients/${row.id}`, 'DELETE')} disabled={busy}>Delete</button>
			</div>
		</Modal>
	{/if}
{/if}

{#if shown}
	{@const s = shown}
	<Modal title={s.title} onclose={() => (shown = null)}>
		<div data-testid="secret-result">
			<label for="sr-id">Client ID</label>
			<div class="copyrow">
				<input id="sr-id" class="mono" readonly value={s.client_id} />
				<CopyButton value={s.client_id} label="Copy the client ID" />
			</div>
			{#if s.client_secret}
				<label for="sr-secret">Client secret <span class="once">Shown one time</span></label>
				<div class="copyrow">
					<input id="sr-secret" class="mono" readonly value={s.client_secret} />
					<CopyButton value={s.client_secret} label="Copy the client secret" />
				</div>
			{/if}
			<div class="actions">
				<button class="primary" onclick={() => (shown = null)}>Done</button>
			</div>
		</div>
	</Modal>
{/if}

<style>
	.header {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: 12px;
		margin-bottom: 8px;
	}
	.header h2 {
		margin: 0;
	}
	.mcp {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 4px 8px;
		margin-bottom: 8px;
	}
	.mcp .pair {
		flex: 1 1 200px;
		min-width: 0;
		display: flex;
		align-items: center;
		gap: 8px;
	}
	.mcp .value {
		flex: 1 1 auto;
		min-width: 0;
		overflow-wrap: anywhere;
	}
	.mcp :global(.copy),
	.idrow :global(.copy) {
		border: 0;
		background: transparent;
	}
	.rows {
		list-style: none;
		padding: 0;
		margin: 0;
	}
	.rows > li {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: 8px;
		padding: 8px 0;
		border-top: 1px solid var(--border);
	}
	.rows > li.off .main {
		opacity: 0.65;
	}
	.main {
		flex: 1 1 auto;
		min-width: 0;
	}
	.head {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 6px 8px;
	}
	.idrow,
	.copyrow {
		display: flex;
		align-items: center;
		gap: 8px;
	}
	.idrow .id {
		min-width: 0;
		overflow-wrap: anywhere;
	}
	.copyrow input {
		flex: 1 1 auto;
		min-width: 0;
	}
	.rows :global(.kebab) {
		width: var(--touch);
		padding: 0;
		border: 0;
		background: transparent;
		font-size: 1.4rem;
		line-height: 1;
	}
	.badge {
		font-size: 0.75rem;
		padding: 2px 8px;
		border-radius: 999px;
		border: 1px solid var(--border);
		color: var(--text-2);
	}
	.badge.on {
		border-color: var(--accent);
		color: var(--accent);
	}
	.once {
		margin-left: 6px;
		padding: 1px 8px;
		border-radius: 999px;
		background: var(--warn-bg);
		color: var(--warn-text);
		font-size: 0.75rem;
		font-weight: 600;
	}
	.small {
		font-size: 0.85rem;
	}
</style>
