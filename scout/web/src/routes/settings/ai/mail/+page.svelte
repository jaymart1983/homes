<!--
	Settings > AI connections > Mail for AI (work package M10, design subsystem-mail.md section 10.3).
	The person selects the mail folders that an AI app can read, and sets the filter keywords.
	Each value shows as Svelte text. Explanations are in tooltips (CLAUDE.md section 8).
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { resolve } from '$app/paths';
	import { api, errorText } from '../../../../lib/api';

	interface Folder {
		account: 'own' | 'alerts';
		mailbox_id: string;
		name: string;
		role: string | null;
		ai_visible: boolean;
		default: boolean;
	}

	interface Policy {
		folders: Folder[];
		keywords: string[];
		daily_limit: number;
		calls_24h: number;
	}

	interface Activity {
		calls: { id: number; at: string; tool: string; client: string; status: string; rows: number | null }[];
		writes_after_mail: { submission_id: number; at: string; client: string; state: string; tag: string }[];
	}

	const ACCOUNT_TEXT = { own: 'Your mailbox', alerts: 'Alerts' };

	let policy = $state<Policy | null>(null);
	let activity = $state<Activity | null>(null);
	let keywordText = $state('');
	let error = $state('');
	let busy = $state(false);

	function when(value: string): string {
		return new Date(value).toLocaleString();
	}

	async function load() {
		try {
			policy = await api<Policy>('/api/mail/ai');
			keywordText = policy.keywords.join(', ');
			activity = await api<Activity>('/api/mail/ai/activity');
		} catch (err) {
			error = errorText(err);
		}
	}

	async function setFolder(folder: Folder, visible: boolean) {
		busy = true;
		error = '';
		try {
			await api('/api/mail/ai/folders', {
				method: 'PUT',
				body: { account: folder.account, mailbox_id: folder.mailbox_id, ai_visible: visible }
			});
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
			await load();
		}
	}

	async function saveKeywords(e: SubmitEvent) {
		e.preventDefault();
		busy = true;
		error = '';
		try {
			const keywords = keywordText
				.split(',')
				.map((w) => w.trim())
				.filter((w) => w.length > 0);
			await api('/api/mail/ai/keywords', { method: 'PUT', body: { keywords } });
			await load();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	onMount(load);
</script>

<svelte:head><title>Mail for AI · Scout Guide</title></svelte:head>

<main class="page">
	<p><a href={resolve('/settings/ai')}>AI connections</a></p>
	<h1>Mail for AI</h1>
	{#if error}<p class="error" role="alert">{error}</p>{/if}

	<section class="card" aria-labelledby="folders-h">
		<h2 id="folders-h" title="An AI app with the mail permission reads only the selected folders. Junk, Trash, Drafts and Quarantine are never available.">
			Folders
		</h2>
		{#if policy === null}
			<p class="muted">Loading…</p>
		{:else}
			<ul class="rows">
				{#each policy.folders as f (f.account + f.mailbox_id)}
					<li>
						<label>
							<input
								type="checkbox"
								checked={f.ai_visible}
								disabled={busy}
								onchange={(e) => setFolder(f, e.currentTarget.checked)}
							/>
							{ACCOUNT_TEXT[f.account]}: {f.name}
						</label>
					</li>
				{/each}
			</ul>
			<p class="small muted" title="The count of mail tool calls of your AI apps in the last 24 hours, and the limit.">
				Calls: {policy.calls_24h} / {policy.daily_limit}
			</p>
		{/if}
	</section>

	<section class="card" aria-labelledby="words-h">
		<h2 id="words-h" title="An AI app never gets a message that holds one of these words. Sign-in codes, password resets and security alerts are always hidden.">
			Hidden words
		</h2>
		<form onsubmit={saveKeywords}>
			<input type="text" bind:value={keywordText} aria-label="Hidden words, with commas" maxlength="1200" />
			<button type="submit" disabled={busy}>Save</button>
		</form>
	</section>

	<section class="card" aria-labelledby="act-h">
		<h2 id="act-h" title="Each mail read of an AI app, and each summary that an AI app sent to Scout after a mail read.">AI activity</h2>
		{#if activity !== null}
			<ul class="rows">
				{#each activity.writes_after_mail as w (w.submission_id)}
					<li class="small">{when(w.at)} · {w.client} · Summary {w.submission_id} · {w.tag}</li>
				{/each}
				{#each activity.calls as c (c.id)}
					<li class="small">{when(c.at)} · {c.client} · {c.tool} · {c.status}</li>
				{/each}
			</ul>
			{#if activity.calls.length === 0}<p class="muted">None</p>{/if}
		{/if}
	</section>
</main>

<style>
	.rows {
		list-style: none;
		padding: 0;
		margin: 0 0 8px;
	}
	.rows > li {
		padding: 6px 0;
		border-bottom: 1px solid var(--border);
	}
	form {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
	}
	form input {
		flex: 1 1 240px;
	}
</style>
