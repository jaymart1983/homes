// Links between mail threads and Scout rows (work package M9, design subsystem-mail.md section 10.1).
// The backend selects the mailbox from the session. The value "account" is only "own" or "alerts".
import { resolve } from '$app/paths';
import { api } from '../api';
import { viewQuery } from './text';
import type { Scope } from './types';

export type LinkEntity = 'listing' | 'place' | 'event';

export interface MailLink {
	id: number;
	account: Scope;
	thread_id: string;
	entity_type: LinkEntity;
	entity_id: number;
	/** manual: a person made it. auto: the alert parser made it. sent_from: a message from the panel. */
	kind: 'manual' | 'auto' | 'sent_from';
	subject: string | null;
	label: string | null;
	created_at: string;
}

export const KIND_TEXT: Record<MailLink['kind'], string> = { manual: 'Linked', auto: 'Alert', sent_from: 'Sent' };

const THREAD_RE = /^[A-Za-z0-9_-]{1,255}$/;

export async function getEntityLinks(type: LinkEntity, id: number, signal?: AbortSignal): Promise<MailLink[]> {
	const p = new URLSearchParams({ entity_type: type, entity_id: String(id) });
	const res = await api<{ links: MailLink[] }>(`/api/mail/links?${p}`, { signal });
	return Array.isArray(res.links) ? res.links.filter((l) => THREAD_RE.test(l.thread_id)) : [];
}

export async function getThreadLinks(account: Scope, threadId: string, signal?: AbortSignal): Promise<MailLink[]> {
	const suffix = account === 'alerts' ? '?account=alerts' : '';
	const res = await api<{ links: MailLink[] }>(`/api/mail/links/thread/${encodeURIComponent(threadId)}${suffix}`, { signal });
	return Array.isArray(res.links) ? res.links : [];
}

export async function addLink(account: Scope, threadId: string, type: LinkEntity, id: number): Promise<MailLink> {
	const res = await api<{ link: MailLink }>('/api/mail/links', {
		method: 'POST',
		body: { account, thread_id: threadId, entity_type: type, entity_id: id }
	});
	return res.link;
}

export function removeLink(id: number): Promise<unknown> {
	return api(`/api/mail/links/${id}`, { method: 'DELETE' });
}

/** The app path of the thread view of a link. */
export function threadHref(link: Pick<MailLink, 'account' | 'thread_id'>): string {
	return `${resolve('/mail/[thread]', { thread: link.thread_id })}${viewQuery({ account: link.account })}`;
}

/** The app path of the linked row: /l/<id>, /p/<id> or /e/<id>. */
export function entityHref(link: Pick<MailLink, 'entity_type' | 'entity_id'>): string {
	const letter = link.entity_type === 'listing' ? 'l' : link.entity_type === 'place' ? 'p' : 'e';
	return `/${letter}/${link.entity_id}`;
}
