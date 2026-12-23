<!--
	Admin > Settings > Backups (admin only, work package DB-BACKUP).
	The worker backs up the database each day at the set time. The card shows the switch, the time, the
	retention numbers, "Back up now" and the last 10 runs. Each explanation is in an info tip.
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { api, errorText } from '../api';
	import { resultText, sizeText, validSettings, whenText, type BackupSettings, type BackupStatus } from './backup';
	import InfoTip from './InfoTip.svelte';

	const BASE = '/api/settings/backup';
	const TIP = 'The worker backs up the database each day at this time. The files are encrypted. Only the database is in the backup. The app code is in GitHub.';
	const KEEP_TIP = 'Number of daily, weekly and monthly backups to keep. The worker removes older backups after each run.';
	const RUN_TIP = 'Starts one backup now. The switch does not need to be on.';

	let status = $state<BackupStatus | null>(null);
	let form = $state<BackupSettings | null>(null);
	let error = $state('');
	let notice = $state('');
	let busy = $state(false);

	const dirty = $derived(!!status && !!form && JSON.stringify(form) !== JSON.stringify(status.settings));
	const valid = $derived(!!status && !!form && validSettings(form, status.limits));

	function apply(s: BackupStatus) {
		status = s;
		form = { ...s.settings };
	}

	async function load() {
		try {
			apply(await api<BackupStatus>(BASE));
			error = '';
		} catch (err) {
			error = errorText(err);
		}
	}

	onMount(load);

	async function save(e: SubmitEvent) {
		e.preventDefault();
		if (!form || !valid) return;
		busy = true;
		notice = '';
		try {
			apply(await api<BackupStatus>(BASE, { method: 'PUT', body: form }));
			error = '';
			notice = 'Saved';
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function runNow() {
		busy = true;
		notice = '';
		try {
			const s = await api<BackupStatus>(`${BASE}/run`, { method: 'POST' });
			status = { ...s, settings: status?.settings ?? s.settings };
			error = '';
			notice = s.queued === 'queued' ? 'Queued' : 'Already queued';
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}
</script>

<section class="card" aria-labelledby="backups-h" data-testid="backups">
	<h2 id="backups-h">Backups <InfoTip text={TIP} /></h2>
	{#if status && form}
		<form onsubmit={save}>
			<label class="switch">
				<input type="checkbox" bind:checked={form.enabled} data-testid="backup-enabled" />
				Daily backup
			</label>
			<label class="time">
				Time ({status.timezone.split('/').pop()?.replace('_', ' ')})
				<input type="time" bind:value={form.time} required data-testid="backup-time" />
			</label>
			<fieldset>
				<legend>Keep <InfoTip text={KEEP_TIP} /></legend>
				<div class="grid">
					<label>
						Daily
						<input type="number" inputmode="numeric" min={status.limits.keep_daily.min} max={status.limits.keep_daily.max} bind:value={form.keep_daily} required />
					</label>
					<label>
						Weekly
						<input type="number" inputmode="numeric" min={status.limits.keep_weekly.min} max={status.limits.keep_weekly.max} bind:value={form.keep_weekly} required />
					</label>
					<label>
						Monthly
						<input type="number" inputmode="numeric" min={status.limits.keep_monthly.min} max={status.limits.keep_monthly.max} bind:value={form.keep_monthly} required />
					</label>
				</div>
			</fieldset>
			<div class="buttons">
				<button class="primary" disabled={busy || !dirty || !valid}>Save</button>
				<button type="button" onclick={runNow} disabled={busy || !!status.job} data-testid="backup-now">Back up now</button>
				<InfoTip text={RUN_TIP} />
			</div>
		</form>
		<div class="small muted" data-testid="backup-next">
			{#if status.job === 'running'}Running now{:else if status.job === 'waiting'}Queued{:else if status.next_run_at}Next: {whenText(status.next_run_at, status.timezone)}{:else}Off{/if}
		</div>
		{#if status.runs.length}
			<table class="runs" data-testid="backup-runs">
				<thead><tr><th>Time</th><th>Size</th><th>Result</th></tr></thead>
				<tbody>
					{#each status.runs as run (run.id)}
						<tr>
							<td>{whenText(run.started_at, status.timezone)}</td>
							<td>{sizeText(run.size_bytes)}</td>
							<td class={run.result} title={run.error ?? undefined}>{resultText(run)}</td>
						</tr>
					{/each}
				</tbody>
			</table>
		{:else}
			<div class="small muted">No backups yet</div>
		{/if}
	{/if}
	{#if notice}<p class="small" role="status">{notice}</p>{/if}
	{#if error}<p class="error" role="alert">{error}</p>{/if}
</section>

<style>
	form {
		display: flex;
		flex-direction: column;
		gap: 8px;
	}
	.switch {
		display: flex;
		align-items: center;
		gap: 10px;
		min-height: var(--touch);
		margin: 0;
		color: var(--text);
		font-size: 1rem;
	}
	.switch input {
		width: 20px;
		height: 20px;
		min-height: 20px;
	}
	.time {
		max-width: 180px;
	}
	fieldset {
		border: 0;
		margin: 0;
		padding: 0;
		min-width: 0;
	}
	legend {
		display: flex;
		align-items: center;
		gap: 6px;
		padding: 0;
		margin-bottom: 4px;
	}
	.grid {
		display: grid;
		grid-template-columns: repeat(3, minmax(0, 1fr));
		gap: 8px 12px;
	}
	.grid input,
	.time input {
		width: 100%;
	}
	.buttons {
		display: flex;
		align-items: center;
		flex-wrap: wrap;
		gap: 8px;
	}
	.runs {
		width: 100%;
		border-collapse: collapse;
		margin-top: 8px;
		font-size: 0.85rem;
	}
	.runs th,
	.runs td {
		text-align: left;
		padding: 4px 6px;
		border-bottom: 1px solid var(--border);
	}
	.runs td.error {
		color: var(--danger);
	}
	.small {
		font-size: 0.85rem;
	}
</style>
