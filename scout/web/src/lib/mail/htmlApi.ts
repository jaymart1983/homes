// Calls for the HTML view and the attachments of a message (scout/scout/api/content.py, work package M6).
import { api } from '../api';
import type { Scope } from './types';

export interface MessageHtml {
	id: string;
	html: string;
	css: string;
	truncated: boolean;
	images: {
		shown: boolean;
		blocked: number;
		proxied: number;
		always: boolean;
		can_show: boolean;
		proxy_origin: string | null;
	};
}

export interface AttachmentLink {
	url: string;
	inline: boolean;
	expires_in: number;
}

// The content origin shows only these types in the browser. Each other type is a download.
export const PREVIEW_TYPES = new Set(['application/pdf', 'image/jpeg', 'image/png', 'image/gif', 'image/webp']);

function query(account: Scope, images = false): string {
	const p = new URLSearchParams();
	if (account === 'alerts') p.set('account', 'alerts');
	if (images) p.set('images', '1');
	const text = p.toString();
	return text ? `?${text}` : '';
}

export function getMessageHtml(account: Scope, emailId: string, images: boolean, signal?: AbortSignal): Promise<MessageHtml> {
	return api<MessageHtml>(`/api/mail/messages/${encodeURIComponent(emailId)}/html${query(account, images)}`, { signal });
}

export function setImagesAlways(account: Scope, emailId: string, allow: boolean): Promise<unknown> {
	return api(`/api/mail/messages/${encodeURIComponent(emailId)}/images/always${query(account)}`, { method: 'POST', body: { allow } });
}

export function getAttachmentLink(account: Scope, emailId: string, partId: string, inline: boolean): Promise<AttachmentLink> {
	const path = `/api/mail/messages/${encodeURIComponent(emailId)}/attachments/${encodeURIComponent(partId)}/link${query(account)}`;
	return api<AttachmentLink>(path, { method: 'POST', body: { inline } });
}
