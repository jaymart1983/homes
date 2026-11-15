<!-- "Mail" section of the listing panel and the place panel (work package M9, design subsystem-mail.md 10.1):
     the mail threads that are linked to the row. A link names the thread, so a new reply keeps it.
     The section shows nothing when the row has no link or when the user has no mail account.
     Each mail string is text and never HTML. -->
<script lang="ts">
	import { errorText } from '../api';
	import { date } from '../format';
	import { getEntityLinks, KIND_TEXT, removeLink, threadHref, type LinkEntity, type MailLink } from './links';

	interface Props {
		entityType: LinkEntity;
		entityId: number;
	}
	let { entityType, entityId }: Props = $props();

	let links = $state<MailLink[]>([]);
	let error = $state('');
	let busy = $state(false);

	$effect(() => {
		const type = entityType;
		const id = entityId;
		links = [];
		error = '';
		const ctrl = new AbortController();
		// A failure hides the section. The panel works with no mail server.
		getEntityLinks(type, id, ctrl.signal)
			.then((rows) => (links = rows))
			.catch(() => {});
		return () => ctrl.abort();
	});

	async function remove(link: MailLink) {
		busy = true;
		error = '';
		try {
			await removeLink(link.id);
			links = links.filter((l) => l.id !== link.id);
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}
</script>

{#if links.length}
	<section data-testid="mail-links">
		<h3>Mail</h3>
		<ul>
			{#each links as link (link.id)}
				<li>
					<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -- threadHref() uses resolve(). -->
					<a href={threadHref(link)}>{link.subject || '(no subject)'}</a>
					<span class="muted">{KIND_TEXT[link.kind] ?? link.kind} · {date(link.created_at) ?? ''}</span>
					<button class="x" aria-label="Remove link" title="Remove the link. The message stays." onclick={() => remove(link)} disabled={busy}>×</button>
				</li>
			{/each}
		</ul>
		{#if error}<p class="error" role="alert">{error}</p>{/if}
	</section>
{/if}

<style>
	h3 {
		font-size: 1rem;
		margin: 16px 0 6px;
	}
	ul {
		list-style: none;
		padding: 0;
		margin: 0;
		font-size: 0.9rem;
	}
	li {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 4px 8px;
		min-height: var(--touch);
	}
	a {
		flex: 1 1 160px;
		min-width: 0;
		overflow-wrap: anywhere;
		color: var(--accent);
	}
	.muted {
		color: var(--text-2);
		font-size: 0.8rem;
	}
	.x {
		min-width: var(--touch);
		min-height: var(--touch);
		padding: 0;
		border: none;
		background: none;
		font-size: 1.3rem;
		color: var(--text-2);
	}
	.error {
		color: var(--danger, #b00020);
		font-size: 0.85rem;
	}
</style>
