<!-- Thread list (design subsystem-mail.md section 9.1): sender, subject, snippet and date of each thread.
     Each value is text. A search hit shows the snippet with the found words marked.
     In the Drafts folder, a row opens the draft in the compose screen. -->
<script lang="ts">
	import { resolve } from '$app/paths';
	import { composeQuery } from './compose';
	import { ID_RE, listDate, senderText, viewQuery, type MailView } from './text';
	import type { ThreadRow } from './types';

	let { threads, view, drafts = false }: { threads: ThreadRow[]; view: MailView; drafts?: boolean } = $props();

	const rows = $derived(threads.filter((t) => t && typeof t.thread_id === 'string' && ID_RE.test(t.thread_id)));
	const query = $derived(viewQuery(view));

	function href(t: ThreadRow): string {
		if (drafts && ID_RE.test(t.email_id)) return `${resolve('/mail/compose')}${composeQuery(view, { draft: t.email_id })}`;
		return `${resolve('/mail/[thread]', { thread: t.thread_id })}${query}`;
	}
</script>

<ul aria-label="Threads">
	{#each rows as t (t.email_id)}
		<li>
			<!-- The path comes from resolve(). The query names the view to go back to. -->
			<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -->
			<a href={href(t)} class:unread={t.unread}>
				<span class="top">
					<span class="from">
						{#if t.unread}<span class="dot" aria-hidden="true"></span><span class="sr">Unread.</span>{/if}
						{senderText(t.from)}
					</span>
					{#if t.message_count > 1}<span class="n" aria-hidden="true">{t.message_count}</span><span class="sr">{t.message_count} messages.</span>{/if}
					{#if t.flagged}<span class="flag" aria-hidden="true">★</span><span class="sr">Flagged.</span>{/if}
					{#if t.has_attachment}<span class="clip" aria-hidden="true">📎</span><span class="sr">Has an attachment.</span>{/if}
					<span class="date">{listDate(t.received_at)}</span>
				</span>
				<span class="subject">
					{#if t.subject_marks && t.subject_marks.length}
						{#each t.subject_marks as s, i (i)}{#if s.mark}<mark>{s.text}</mark>{:else}{s.text}{/if}{/each}
					{:else}
						{t.subject || '(no subject)'}
					{/if}
				</span>
				<span class="preview">
					{#if t.snippet && t.snippet.length}
						{#each t.snippet as s, i (i)}{#if s.mark}<mark>{s.text}</mark>{:else}{s.text}{/if}{/each}
					{:else}
						{t.preview ?? ''}
					{/if}
				</span>
			</a>
		</li>
	{/each}
</ul>

<style>
	ul {
		list-style: none;
		margin: 0;
		padding: 0;
		background: var(--surface);
		border: 1px solid var(--border);
		border-radius: var(--radius);
		overflow: hidden;
	}
	li + li {
		border-top: 1px solid var(--border);
	}
	a {
		display: flex;
		flex-direction: column;
		gap: 2px;
		min-height: 64px;
		padding: 10px 12px;
		color: var(--text);
		text-decoration: none;
	}
	.top {
		display: flex;
		align-items: center;
		gap: 8px;
	}
	.from {
		flex: 1;
		min-width: 0;
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}
	.unread .from,
	.unread .subject {
		font-weight: 700;
	}
	.dot {
		display: inline-block;
		width: 8px;
		height: 8px;
		margin-right: 6px;
		border-radius: 50%;
		background: var(--accent);
	}
	.n {
		padding: 0 6px;
		border-radius: 10px;
		background: var(--surface-2);
		color: var(--text-2);
		font-size: 0.8rem;
	}
	.flag {
		color: var(--favorite);
	}
	.clip {
		font-size: 0.85rem;
	}
	.date {
		flex: none;
		color: var(--text-2);
		font-size: 0.85rem;
	}
	.subject,
	.preview {
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}
	.preview {
		color: var(--text-2);
		font-size: 0.9rem;
		min-height: 1.3em;
	}
	mark {
		background: var(--warn-bg);
		color: var(--warn-text);
		border-radius: 3px;
	}
	.sr {
		position: absolute;
		width: 1px;
		height: 1px;
		overflow: hidden;
		clip-path: inset(50%);
		white-space: nowrap;
	}
</style>
