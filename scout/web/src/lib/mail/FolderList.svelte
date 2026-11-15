<!-- Folder list (design subsystem-mail.md section 9.1): Inbox, Drafts, Sent, Archive, Junk with a count, Held, Trash,
     custom folders and the shared alerts Inbox (read-only). Each name is text. -->
<script lang="ts">
	import { resolve } from '$app/paths';
	import { folderName, viewQuery, type FolderRow, type MailView } from './text';

	let { rows, view, onpick }: { rows: FolderRow[]; view: MailView; onpick?: () => void } = $props();

	function current(row: FolderRow): boolean {
		if (view.q && view.account === 'own') return false;
		if (row.account !== view.account) return false;
		if (row.account === 'alerts') return true;
		return view.box ? row.id === view.box : row.role === 'inbox';
	}

	// The Inbox is the default folder. Its address has no mailbox ID.
	function query(row: FolderRow): string {
		if (row.account === 'alerts') return viewQuery({ account: 'alerts' });
		return row.role === 'inbox' ? '' : viewQuery({ account: 'own', box: row.id });
	}
</script>

<nav aria-label="Folders">
	{#each rows as row (row.account + ':' + (row.id ?? row.label))}
		{#if row.id}
			<!-- The path comes from resolve(). The query names the folder. -->
			<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
			<a href={`${resolve('/mail')}${query(row)}`}
				data-folder={row.label}
				aria-label={folderName(row)}
				aria-current={current(row) ? 'page' : undefined}
				class:on={current(row)}
				class:split={row.account === 'alerts'}
				onclick={() => onpick?.()}
			>
				<span class="name">{row.label}</span>
				{#if row.readOnly}<span class="tag" title="Both persons can read this mailbox. No person can change it.">Read-only</span>{/if}
				{#if row.count > 0}<span class="count" class:total={row.countKind === 'threads'}>{row.count}</span>{/if}
			</a>
		{:else}
			<!-- The folder does not exist on the mail server until the first message goes into it. -->
			<span role="link" aria-disabled="true" data-folder={row.label} class="off" title="No held message.">
				<span class="name">{row.label}</span>
			</span>
		{/if}
	{/each}
</nav>

<style>
	nav {
		display: flex;
		flex-direction: column;
		gap: 2px;
	}
	a,
	.off {
		display: flex;
		align-items: center;
		gap: 8px;
		min-height: var(--touch);
		padding: 0 12px;
		border-radius: var(--radius);
		color: var(--text);
		text-decoration: none;
	}
	a.on {
		background: var(--surface-2);
		font-weight: 600;
	}
	a.split {
		margin-top: 8px;
	}
	.off {
		color: var(--text-2);
	}
	.name {
		flex: 1;
		min-width: 0;
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}
	.tag {
		font-size: 0.75rem;
		font-weight: 400;
		color: var(--text-2);
	}
	.count {
		min-width: 24px;
		padding: 0 6px;
		border-radius: 12px;
		background: var(--accent);
		color: var(--accent-text);
		font-size: 0.8rem;
		font-weight: 600;
		text-align: center;
	}
	.count.total {
		background: var(--surface-2);
		color: var(--text-2);
	}
</style>
