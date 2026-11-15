<!--
	Profile > Connected AI apps (PLAN.md section 7.1, MCP-01).
	Each person sees the AI apps (Claude, Gemini, other MCP clients) that hold a token, and can revoke them.
	Each value shows as Svelte text. A redirect URI stays plain text (no link).
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { api, errorText } from '../api';
	import CopyButton from './CopyButton.svelte';
	import InfoTip from './InfoTip.svelte';
	import Modal from './Modal.svelte';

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

	const SCOPE_TEXT: Record<string, string> = {
		'scout:read': 'Read Scout data',
		'scout:write': 'Send summaries and corrections',
		'mail:read': 'Read the Scout mailbox'
	};

	/** A parent increases this number to make the list load again. */
	let { refresh = 0, onchange }: { refresh?: number; onchange?: () => void } = $props();

	let connections = $state<Connection[]>([]);
	let loaded = $state(false);
	let error = $state('');
	let asking = $state<Connection | null>(null);
	let busy = $state(false);

	const mcpUrl = typeof location === 'undefined' ? '/mcp' : `${location.origin}/mcp`;

	function when(v: string | null): string {
		if (!v) return 'never';
		const d = new Date(v);
		return Number.isNaN(d.getTime()) ? v : d.toLocaleString('en-US', { dateStyle: 'medium', timeStyle: 'short' });
	}

	function appName(row: Connection): string {
		return row.client_name ?? row.kind_label;
	}

	function details(c: Connection): string {
		const scopes = c.scopes.map((s) => SCOPE_TEXT[s] ?? s).join(', ');
		return `Permissions: ${scopes}. Redirect URI: ${c.redirect_uris.join(', ')}. Connected ${when(c.connected_at)}.`;
	}

	async function load() {
		error = '';
		try {
			connections = (await api<{ connections: Connection[] }>('/api/ai/connections')).connections;
		} catch (err) {
			error = errorText(err);
		} finally {
			loaded = true;
		}
	}

	onMount(load);

	let seen = 0;
	$effect(() => {
		if (refresh !== seen) {
			seen = refresh;
			void load();
		}
	});

	async function revoke(c: Connection) {
		busy = true;
		error = '';
		try {
			await api(`/api/ai/connections/${c.id}/revoke`, { method: 'POST' });
			asking = null;
			await load();
			onchange?.();
		} catch (err) {
			asking = null;
			error = errorText(err);
		} finally {
			busy = false;
		}
	}
</script>

<section class="card" aria-labelledby="apps-h" data-testid="connected-apps">
	<h2 id="apps-h">
		Connected AI apps
		<InfoTip
			text="AI apps that can use Scout with your account. Revoke removes each token of the app. The app must then ask for a new approval with your password and a TOTP code."
		/>
	</h2>
	<div class="mcp">
		<span class="muted small">
			MCP address
			<InfoTip
				text="Type this address in the AI app, with no slash at the end. Claude: Settings, Connectors, Add custom connector. Gemini: type the client ID and the secret of an OAuth client in Advanced features."
			/>
		</span>
		<span class="pair">
			<span class="mono small value">{mcpUrl}</span>
			<CopyButton value={mcpUrl} label="Copy the MCP address" />
		</span>
	</div>
	{#if loaded && connections.length === 0}<p class="muted">None</p>{/if}
	<ul class="rows">
		{#each connections as c (c.id)}
			<li>
				<div class="main">
					<div class="head">
						<strong>{appName(c)}</strong>
						{#if appName(c) !== c.kind_label}<span class="badge">{c.kind_label}</span>{/if}
						{#if c.read_only}<span class="badge">Read only</span>{/if}
						<InfoTip text={details(c)} />
					</div>
					<div class="small muted">Last use {when(c.last_used_at)}</div>
				</div>
				<button onclick={() => (asking = c)}>Revoke</button>
			</li>
		{/each}
	</ul>
	{#if error}<p class="error" role="alert">{error}</p>{/if}
</section>

{#if asking}
	{@const c = asking}
	<Modal title={`Revoke ${appName(c)}?`} onclose={() => (asking = null)}>
		<p class="small">Each token of this app for your account is removed.</p>
		<div class="actions">
			<button type="button" onclick={() => (asking = null)} disabled={busy}>Cancel</button>
			<button class="danger" onclick={() => revoke(c)} disabled={busy}>Revoke</button>
		</div>
	</Modal>
{/if}

<style>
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
	}
	.mcp :global(.copy) {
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
		gap: 12px;
		padding: 10px 0;
		border-top: 1px solid var(--border);
	}
	.main {
		min-width: 0;
	}
	.head {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 6px 8px;
	}
	.badge {
		font-size: 0.75rem;
		padding: 2px 8px;
		border-radius: 999px;
		border: 1px solid var(--border);
		color: var(--text-2);
	}
	.rows button {
		flex: none;
	}
	.small {
		font-size: 0.85rem;
	}
</style>
