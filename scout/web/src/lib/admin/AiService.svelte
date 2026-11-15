<!--
	Admin > Settings > AI Service (admin only, work package OAUTH-UI).
	One row: the Claude API key. The value shows "Set ••••abcd" or "Not set". The page never gets the full key.
	Replace opens a dialog with a password field. Remove asks for a confirm.
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { api, errorText } from '../api';
	import InfoTip from './InfoTip.svelte';
	import Modal from './Modal.svelte';

	interface KeyState {
		set: boolean;
		last4: string | null;
		updated_at: string | null;
	}

	const KEY_TIP = 'The worker uses this key for the Claude API. Scout stores it encrypted. With no key here, the worker uses the key file.';

	let key = $state<KeyState | null>(null);
	let error = $state('');
	let busy = $state(false);
	let replacing = $state(false);
	let removing = $state(false);
	let newKey = $state('');
	let dialogError = $state('');

	const value = $derived(!key ? '' : key.set ? `Set ••••${key.last4 ?? ''}` : 'Not set');

	function when(v: string | null): string {
		if (!v) return '';
		const d = new Date(v);
		return Number.isNaN(d.getTime()) ? v : d.toLocaleString('en-US', { dateStyle: 'medium', timeStyle: 'short' });
	}

	async function load() {
		try {
			key = (await api<{ claude_key: KeyState }>('/api/ai/service')).claude_key;
			error = '';
		} catch (err) {
			error = errorText(err);
		}
	}

	onMount(load);

	function openReplace() {
		newKey = '';
		dialogError = '';
		replacing = true;
	}

	function openRemove() {
		dialogError = '';
		removing = true;
	}

	function close() {
		newKey = '';
		replacing = false;
		removing = false;
	}

	async function run(path: string, method: string, body?: unknown) {
		busy = true;
		dialogError = '';
		try {
			key = (await api<{ claude_key: KeyState }>(path, { method, body })).claude_key;
			close();
		} catch (err) {
			dialogError = errorText(err);
		} finally {
			busy = false;
		}
	}

	function save(e: SubmitEvent) {
		e.preventDefault();
		void run('/api/ai/service/claude-key', 'PUT', { key: newKey });
	}
</script>

<section class="card" aria-labelledby="ai-service-h" data-testid="ai-service">
	<h2 id="ai-service-h">AI Service</h2>
	<div class="row">
		<div class="main">
			<div class="head"><strong>Claude API key</strong> <InfoTip text={KEY_TIP} /></div>
			<div class="small muted" data-testid="claude-key-value" title={key?.updated_at ? `Changed ${when(key.updated_at)}` : undefined}>{value}</div>
		</div>
		{#if key}
			<div class="buttons">
				<button onclick={openReplace}>{key.set ? 'Replace' : 'Add'}</button>
				{#if key.set}<button class="danger" onclick={openRemove}>Remove</button>{/if}
			</div>
		{/if}
	</div>
	{#if error}<p class="error" role="alert">{error}</p>{/if}
</section>

{#if replacing}
	<Modal title="Claude API key" onclose={close}>
		<form onsubmit={save}>
			<label for="ai-key">New key</label>
			<input id="ai-key" class="mono" type="password" autocomplete="off" spellcheck="false" maxlength="300" bind:value={newKey} required />
			{#if dialogError}<p class="error" role="alert">{dialogError}</p>{/if}
			<div class="actions">
				<button type="button" onclick={close} disabled={busy}>Cancel</button>
				<button class="primary" disabled={busy}>Save</button>
			</div>
		</form>
	</Modal>
{/if}

{#if removing}
	<Modal title="Remove the Claude API key?" onclose={close}>
		<p class="small">The worker then uses the key file.</p>
		{#if dialogError}<p class="error" role="alert">{dialogError}</p>{/if}
		<div class="actions">
			<button type="button" onclick={close} disabled={busy}>Cancel</button>
			<button class="danger" onclick={() => run('/api/ai/service/claude-key', 'DELETE')} disabled={busy}>Remove</button>
		</div>
	</Modal>
{/if}

<style>
	.row {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		justify-content: space-between;
		gap: 8px 12px;
	}
	.main {
		flex: 1 1 160px;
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
