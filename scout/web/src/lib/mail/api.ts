// Calls to the mail API. The browser holds no mail credential. The session cookie is the only credential.
// The backend selects the mail account from the session. The value "account" is only "own" or "alerts".
import { api } from '../api';
import type { Mailboxes, MoveTarget, Scope, Thread, ThreadPage } from './types';

export const PAGE_SIZE = 50;

export function getMailboxes(signal?: AbortSignal): Promise<Mailboxes> {
	return api<Mailboxes>('/api/mail/mailboxes', { signal });
}

export interface ThreadQuery {
	account: Scope;
	mailbox: string | null;
	q: string;
	position: number;
}

export function getThreads(query: ThreadQuery, signal?: AbortSignal): Promise<ThreadPage> {
	const p = new URLSearchParams({ account: query.account });
	if (query.mailbox) p.set('mailbox', query.mailbox);
	if (query.q) p.set('q', query.q);
	if (query.position > 0) p.set('position', String(query.position));
	p.set('limit', String(PAGE_SIZE));
	return api<ThreadPage>(`/api/mail/threads?${p}`, { signal });
}

export function getThread(account: Scope, threadId: string, signal?: AbortSignal): Promise<Thread> {
	const suffix = account === 'alerts' ? '?account=alerts' : '';
	return api<Thread>(`/api/mail/threads/${encodeURIComponent(threadId)}${suffix}`, { signal });
}

// Each change goes to the own mailbox. The shared alerts mailbox is read-only.

export function setThreadSeen(threadId: string, seen: boolean): Promise<unknown> {
	return api(`/api/mail/threads/${encodeURIComponent(threadId)}/seen`, { method: 'POST', body: { seen } });
}

export function moveThread(threadId: string, to: MoveTarget, fromMailbox: string | null): Promise<unknown> {
	const body: Record<string, string> = { to };
	if (fromMailbox) body.from_mailbox = fromMailbox;
	return api(`/api/mail/threads/${encodeURIComponent(threadId)}/move`, { method: 'POST', body });
}

export function setFlagged(emailId: string, flagged: boolean): Promise<unknown> {
	return api(`/api/mail/messages/${encodeURIComponent(emailId)}/flags`, { method: 'POST', body: { flagged } });
}
