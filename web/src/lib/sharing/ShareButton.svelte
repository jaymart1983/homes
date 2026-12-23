<!-- Reusable Share button + modal for individual Files, Saved Searches, Saved Areas, Listing marks, or Mortgage profile. -->
<script lang="ts">
	import { errorText } from '../api';
	import {
		listItemShares,
		listSharePeople,
		removeItemShare,
		upsertItemShare,
		type ItemShareRow,
		type ShareItemType,
		type SharePermission,
		type SharePerson
	} from './api';

	let {
		itemType,
		itemId,
		title = 'Share item',
		compact = false,
		round = false,
		allowEdit = true
	}: {
		itemType: ShareItemType;
		itemId: number;
		title?: string;
		compact?: boolean;
		round?: boolean;
		allowEdit?: boolean;
	} = $props();

	let open = $state(false);
	let loading = $state(false);
	let busy = $state(false);
	let error = $state('');
	let people = $state<SharePerson[]>([]);
	let outgoing = $state<ItemShareRow[]>([]);
	let selectedUserId = $state<number>(0);
	let permission = $state<SharePermission>('view');

	async function load() {
		loading = true;
		error = '';
		try {
			const [p, s] = await Promise.all([listSharePeople(), listItemShares(itemType, itemId)]);
			people = p;
			outgoing = s.outgoing;
			if (!selectedUserId && p.length > 0) {
				const unshared = p.find((u) => !s.outgoing.some((o) => o.user_id === u.id));
				selectedUserId = (unshared ?? p[0]).id;
			}
		} catch (err) {
			error = errorText(err);
		} finally {
			loading = false;
		}
	}

	function openModal(e: MouseEvent) {
		e.stopPropagation();
		open = true;
		void load();
	}

	function closeModal() {
		open = false;
		error = '';
	}

	async function addShare(e: SubmitEvent) {
		e.preventDefault();
		if (!selectedUserId) return;
		busy = true;
		error = '';
		try {
			await upsertItemShare(selectedUserId, itemType, itemId, allowEdit ? permission : 'view');
			await load();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function changePerm(row: ItemShareRow, next: SharePermission) {
		busy = true;
		error = '';
		try {
			await upsertItemShare(row.user_id, itemType, itemId, next);
			await load();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function revoke(row: ItemShareRow) {
		busy = true;
		error = '';
		try {
			await removeItemShare(row.id);
			await load();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}
</script>

<button
	type="button"
	class="share-trigger"
	class:compact
	class:round
	onclick={openModal}
	aria-label={title}
	title={title}
>
	{#if round}
		<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
			<circle cx="18" cy="5" r="3" />
			<circle cx="6" cy="12" r="3" />
			<circle cx="18" cy="19" r="3" />
			<line x1="8.59" y1="13.51" x2="15.42" y2="17.49" />
			<line x1="15.41" y1="6.51" x2="8.59" y2="10.49" />
		</svg>
	{:else}
		Share
	{/if}
</button>

{#if open}
	<!-- svelte-ignore a11y_click_events_have_key_events -->
	<!-- svelte-ignore a11y_no_static_element_interactions -->
	<div class="backdrop" onclick={closeModal}>
		<div
			class="dialog card"
			role="dialog"
			aria-modal="true"
			aria-label={title}
			tabindex="-1"
			onclick={(e) => e.stopPropagation()}
			onkeydown={(e) => e.key === 'Escape' && closeModal()}
		>
			<div class="head">
				<h3>{title}</h3>
				<button type="button" class="close" onclick={closeModal} aria-label="Close">×</button>
			</div>

			{#if loading}
				<p class="muted">Loading…</p>
			{:else if people.length === 0}
				<p class="muted">No other users are on this server yet.</p>
			{:else}
				<form class="add-row" onsubmit={addShare}>
					<select aria-label="Person" bind:value={selectedUserId} disabled={busy}>
						{#each people as u (u.id)}
							<option value={u.id}>{u.display_name}{u.email ? ` (${u.email})` : ''}</option>
						{/each}
					</select>
					{#if allowEdit}
						<select aria-label="Permission" bind:value={permission} disabled={busy}>
							<option value="view">Can view</option>
							<option value="edit">Can edit</option>
						</select>
					{/if}
					<button type="submit" class="primary" disabled={busy || !selectedUserId}>Share</button>
				</form>
			{/if}

			{#if outgoing.length > 0}
				<ul class="list">
					{#each outgoing as row (row.id)}
						<li>
							<div class="who">
								<strong>{row.display_name}</strong>
								{#if row.email}<span class="muted small">{row.email}</span>{/if}
							</div>
							<div class="controls">
								{#if allowEdit}
									<select
										aria-label="Permission for {row.display_name}"
										value={row.permission}
										disabled={busy}
										onchange={(e) => changePerm(row, (e.currentTarget as HTMLSelectElement).value as SharePermission)}
									>
										<option value="view">View</option>
										<option value="edit">Edit</option>
									</select>
								{:else}
									<span class="muted small">View</span>
								{/if}
								<button type="button" onclick={() => revoke(row)} disabled={busy}>Remove</button>
							</div>
						</li>
					{/each}
				</ul>
			{:else if !loading && people.length > 0}
				<p class="muted small">Not shared individually yet. Whole-account collaborators still have access.</p>
			{/if}

			{#if error}<p class="error" role="alert">{error}</p>{/if}
		</div>
	</div>
{/if}

<style>
	.share-trigger {
		font-size: 0.85rem;
		padding: 5px 10px;
		min-height: 30px;
		cursor: pointer;
	}
	.share-trigger.compact {
		font-size: 0.78rem;
		padding: 3px 8px;
		min-height: 26px;
	}
	.share-trigger.round {
		display: inline-flex;
		align-items: center;
		justify-content: center;
		width: 32px;
		height: 32px;
		min-height: 0;
		padding: 0;
		border: 1px solid var(--border);
		border-radius: 50%;
		background: var(--surface);
		color: var(--text-2, inherit);
	}
	.share-trigger.round:hover {
		border-color: var(--accent);
		color: var(--accent);
	}
	.backdrop {
		position: fixed;
		inset: 0;
		z-index: 90;
		background: rgba(0, 0, 0, 0.45);
		display: grid;
		place-items: center;
		padding: 16px;
	}
	.dialog {
		width: 100%;
		max-width: 440px;
		max-height: 85vh;
		overflow: auto;
	}
	.head {
		display: flex;
		justify-content: space-between;
		align-items: center;
		gap: 8px;
		margin-bottom: 12px;
	}
	.head h3 {
		margin: 0;
		font-size: 1.05rem;
	}
	.close {
		border: none;
		background: none;
		font-size: 1.4rem;
		line-height: 1;
		padding: 4px 8px;
		cursor: pointer;
	}
	.add-row {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
		margin-bottom: 14px;
	}
	.add-row select {
		flex: 1 1 130px;
		min-width: 0;
	}
	.list {
		list-style: none;
		padding: 0;
		margin: 0;
	}
	.list li {
		display: flex;
		justify-content: space-between;
		align-items: center;
		gap: 10px;
		padding: 8px 0;
		border-top: 1px solid var(--border);
	}
	.who {
		display: flex;
		flex-direction: column;
		min-width: 0;
	}
	.controls {
		display: flex;
		align-items: center;
		gap: 6px;
		flex: none;
	}
	.small {
		font-size: 0.82rem;
	}
</style>
