<!--
	Profile > OAuth Clients (admin only, PLAN.md section 7.1, work package OAUTH-UI).
	The admin adds a client, sees its client ID and secret one time, resets the secret, renames or deletes it.
	A client with a redirect URI is a custom client with a secret. A client with no redirect URI binds the
	first Google (Gemini) redirect URI that connects in the next 15 minutes.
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
		bind_until: string | null;
		users: { user: string; tokens: number }[];
	}

	/** The values that Scout shows one time after an add or a secret reset. */
	interface Shown {
		title: string;
		client_id: string;
		client_secret: string | null;
	}

	type Ask = { action: 'reset' | 'delete' | 'rename'; row: ClientRow };

	const BIND_MINUTES = 15;
	const REDIRECT_HELP = `Optional. Empty: the first Google Gemini redirect URI that connects in the next ${BIND_MINUTES} minutes is bound to the client. With a URI: only this exact URI works (https).`;

	let { onchange }: { onchange?: () => void } = $props();

	let clients = $state<ClientRow[]>([]);
	let loaded = $state(false);
	let error = $state('');
	let busy = $state(false);

	let adding = $state(false);
	let newName = $state('');
	let newRedirect = $state('');
	let dialogError = $state('');
	let ask = $state<Ask | null>(null);
	let renameTo = $state('');
	let shown = $state<Shown | null>(null);

	function when(v: string | null): string {
		if (!v) return 'never';
		const d = new Date(v);
		return Number.isNaN(d.getTime()) ? v : d.toLocaleString('en-US', { dateStyle: 'medium', timeStyle: 'short' });
	}

	function nameOf(row: ClientRow): string {
		return row.client_name ?? row.kind_label;
	}

	function waiting(row: ClientRow): boolean {
		return row.redirect_uris.length === 0;
	}

	function details(row: ClientRow): string {
		const uri = row.redirect_uris.length ? row.redirect_uris.join(', ') : row.bind_until ? `not bound, open until ${when(row.bind_until)}` : 'not bound';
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
			onchange?.();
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
		newRedirect = '';
		dialogError = '';
		adding = true;
	}

	async function add(e: SubmitEvent) {
		e.preventDefault();
		const uri = newRedirect.trim();
		const made = await change(() =>
			api<{ client_id: string; client_secret: string | null }>('/api/ai/clients', {
				method: 'POST',
				body: uri ? { name: newName, redirect_uri: uri } : { name: newName, bind_minutes: BIND_MINUTES }
			})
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

	async function remove(row: ClientRow) {
		const done = await change(() => api(`/api/ai/clients/${row.id}`, { method: 'DELETE' }));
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
		if (row.confidential && row.registration !== 'cimd') items.push({ label: 'Reset secret', run: () => open('reset', row) });
		items.push({ label: 'Rename', run: () => open('rename', row) });
		if (row.disabled_at) {
			items.push({ label: 'Enable', run: () => void change(() => api(`/api/ai/clients/${row.id}/enable`, { method: 'POST' })) });
		} else if (waiting(row) && row.client_kind === 'gemini' && row.registration === 'manual' && !row.bind_until) {
			items.push({
				label: `Open for ${BIND_MINUTES} minutes`,
				run: () => void change(() => api(`/api/ai/clients/${row.id}/rebind`, { method: 'POST', body: { bind_minutes: BIND_MINUTES } }))
			});
		}
		items.push({ label: 'Delete', danger: true, run: () => open('delete', row) });
		return items;
	}
</script>

<section class="card" aria-labelledby="clients-h" data-testid="oauth-clients">
	<div class="header">
		<h2 id="clients-h">
			OAuth Clients
			<InfoTip text="A client ID and a secret let one AI app connect to Scout. Reset the secret or delete the client to stop the access of the app." />
		</h2>
		<button class="primary" onclick={openAdd}>Add</button>
	</div>
	{#if loaded && clients.length === 0 && !error}<p class="muted">None</p>{/if}
	<ul class="rows">
		{#each clients as c (c.id)}
			<li class:off={c.disabled_at} data-testid="oauth-client">
				<div class="main">
					<div class="head">
						<strong>{nameOf(c)}</strong>
						{#if c.disabled_at}<span class="badge">Disabled</span>{/if}
						{#if waiting(c)}
							<span class="badge" title={c.bind_until ? `The first Google Gemini redirect URI that connects before ${when(c.bind_until)} is bound.` : 'No redirect URI is bound. Open the client again in the menu.'}
								>{c.bind_until ? 'Waiting for connection' : 'Not bound'}</span
							>
						{/if}
						<InfoTip text={details(c)} />
					</div>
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
			<label for="oc-name">Name</label>
			<input id="oc-name" maxlength="60" bind:value={newName} required />
			<label for="oc-uri">Redirect URI <InfoTip text={REDIRECT_HELP} /></label>
			<input
				id="oc-uri"
				class="mono"
				type="url"
				inputmode="url"
				autocapitalize="off"
				autocomplete="off"
				spellcheck="false"
				maxlength="400"
				placeholder="Optional"
				title={REDIRECT_HELP}
				bind:value={newRedirect}
			/>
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
	{:else}
		<Modal title={`Delete ${nameOf(row)}?`} onclose={() => (ask = null)}>
			<p class="small">
				{row.registration === 'cimd'
					? 'The tokens stop now. The client comes back when a person connects the app again.'
					: 'The client ID, the secret and the tokens stop now. This cannot be undone.'}
			</p>
			{#if dialogError}<p class="error" role="alert">{dialogError}</p>{/if}
			<div class="actions">
				<button type="button" onclick={() => (ask = null)} disabled={busy}>Cancel</button>
				<button class="danger" onclick={() => remove(row)} disabled={busy}>Delete</button>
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
	}
	.idrow :global(.copy) {
		border: 0;
		background: transparent;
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
