// Calls to the mail API. The browser holds no mail credential. The session cookie is the only credential.
// The backend selects the mail account from the session. The value "account" is only "own" or "alerts".
import { api, ApiError, csrfToken } from '../api';
import type { ComposeLimits, Draft, DraftBody, DraftSaved, Mailboxes, MoveResult, MoveTarget, Scope, SendResult, Thread, ThreadPage, Uploaded } from './types';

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

/**
 * Move the messages of one thread. With fromMailbox, only the messages in that folder move.
 * With null, the backend moves each message of the thread that is not in Sent, Drafts, Trash or Junk.
 * Send null only from a search of all folders.
 */
export function moveThread(threadId: string, to: MoveTarget, fromMailbox: string | null): Promise<MoveResult> {
	const body: Record<string, string> = { to };
	if (fromMailbox) body.from_mailbox = fromMailbox;
	return api<MoveResult>(`/api/mail/threads/${encodeURIComponent(threadId)}/move`, { method: 'POST', body });
}

export function setFlagged(emailId: string, flagged: boolean): Promise<unknown> {
	return api(`/api/mail/messages/${encodeURIComponent(emailId)}/flags`, { method: 'POST', body: { flagged } });
}

/** Remove one message for all time. The backend accepts only a message that is in Trash. */
export function destroyMessage(emailId: string): Promise<unknown> {
	return api(`/api/mail/messages/${encodeURIComponent(emailId)}`, { method: 'DELETE' });
}

// ---------------------------------------------------------------- compose

export function getComposeLimits(signal?: AbortSignal): Promise<ComposeLimits> {
	return api<ComposeLimits>('/api/mail/compose/limits', { signal });
}

export function getDraft(draftId: string, signal?: AbortSignal): Promise<Draft> {
	return api<Draft>(`/api/mail/drafts/${encodeURIComponent(draftId)}`, { signal });
}

/** Save a draft. Each save gives a new draft ID. With replace_id, the backend removes that earlier draft. */
export function saveDraft(body: DraftBody): Promise<DraftSaved> {
	return api<DraftSaved>('/api/mail/drafts', { method: 'POST', body });
}

export function deleteDraft(draftId: string): Promise<unknown> {
	return api(`/api/mail/drafts/${encodeURIComponent(draftId)}`, { method: 'DELETE' });
}

/** Send one draft. The backend sends a draft one time only, also for two requests. */
export function sendDraft(draftId: string): Promise<SendResult> {
	return api<SendResult>('/api/mail/send', { method: 'POST', body: { draft_id: draftId } });
}

export interface UploadHandle {
	done: Promise<Uploaded>;
	abort: () => void;
}

/**
 * Send one file to the upload route. The request body is the file bytes with no change.
 * onprogress gets a value from 0 to 1.
 */
export function uploadFile(file: Blob, type: string, onprogress?: (part: number) => void): UploadHandle {
	const xhr = new XMLHttpRequest();
	const done = new Promise<Uploaded>((resolve, reject) => {
		xhr.open('POST', '/api/mail/uploads');
		xhr.responseType = 'text';
		xhr.setRequestHeader('Accept', 'application/json');
		xhr.setRequestHeader('Content-Type', type);
		xhr.setRequestHeader('X-CSRF-Token', csrfToken());
		xhr.upload.onprogress = (e) => {
			if (e.lengthComputable && e.total > 0) onprogress?.(e.loaded / e.total);
		};
		xhr.onload = () => {
			let parsed: unknown;
			try {
				parsed = JSON.parse(xhr.responseText);
			} catch {
				parsed = null;
			}
			if (xhr.status >= 200 && xhr.status < 300 && parsed && typeof (parsed as Uploaded).blob_id === 'string') {
				resolve(parsed as Uploaded);
				return;
			}
			const detail = parsed && typeof (parsed as { detail?: unknown }).detail === 'string' ? (parsed as { detail: string }).detail : `The upload failed with status ${xhr.status}.`;
			reject(new ApiError(xhr.status, detail));
		};
		xhr.onerror = () => reject(new ApiError(0, 'The upload failed. Check the connection.'));
		xhr.onabort = () => reject(new ApiError(0, 'The upload was stopped.'));
		xhr.send(file);
	});
	return { done, abort: () => xhr.abort() };
}
