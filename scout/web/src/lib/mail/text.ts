// Text rules of the mail screens. Each function is pure and returns plain data. No function returns HTML.
//
// Link rules for a plain-text message (design subsystem-mail.md section 9.3, "Other rules"):
// - Only an http or https address with a public DNS name becomes a link.
// - The link text is the address text. No link shows one address and opens another.
// - A portal address stays plain text (CLAUDE.md section 8).
// - An address with a user name, a port, an IP address, a local name or a punycode label stays plain text.
import type { Address, Mailboxes, Message, MoveTarget, Scope } from './types';

export const ID_RE = /^[A-Za-z0-9_-]{1,255}$/;

// The portal hosts and portal image hosts of scout/scout/egress/deny.py.
const PORTAL_DOMAINS = ['redfin.com', 'zillow.com', 'realtor.com', 'homes.com', 'trulia.com', 'cdn-redfin.com', 'rdcpix.com', 'zillowstatic.com', 'truliacdn.com', 'move.com'];
const LOCAL_TLDS = new Set(['local', 'localhost', 'internal', 'lan', 'home', 'arpa', 'test', 'invalid', 'example', 'onion']);
const HOST_RE = /^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$/;
const CANDIDATE_RE = /https?:\/\/\S+/gi;
const SAFE_CHARS_RE = /^[A-Za-z0-9\-._~:/?#[\]@!$&()*+,;=%]+$/;
const MAX_URL_CHARS = 2000;

export interface LinkSegment {
	text: string;
	href?: string;
}

function isPortal(host: string): boolean {
	return PORTAL_DOMAINS.some((d) => host === d || host.endsWith('.' + d));
}

/** Return the address when it is safe as a link, or null. */
function safeHref(candidate: string): string | null {
	if (candidate.length > MAX_URL_CHARS || !SAFE_CHARS_RE.test(candidate)) return null;
	let url: URL;
	try {
		url = new URL(candidate);
	} catch {
		return null;
	}
	if (url.protocol !== 'https:' && url.protocol !== 'http:') return null;
	if (url.username || url.password || url.port) return null;
	const host = url.hostname;
	if (!HOST_RE.test(host)) return null;
	const labels = host.split('.');
	if (labels.some((l) => l.startsWith('xn--'))) return null;
	if (LOCAL_TLDS.has(labels[labels.length - 1])) return null;
	if (isPortal(host)) return null;
	// The written text must name the same host as the parsed address. This refuses "https:///host" and "user@host".
	const rest = candidate.slice(candidate.indexOf('://') + 3);
	if (!rest.toLowerCase().startsWith(host)) return null;
	const after = rest.charAt(host.length);
	if (after !== '' && after !== '/' && after !== '?' && after !== '#') return null;
	return candidate;
}

/** Remove the punctuation at the end of an address in a sentence. */
function trimCandidate(raw: string): string {
	let s = raw;
	for (;;) {
		const last = s.charAt(s.length - 1);
		if ('.,;:!?\'"<>'.includes(last)) s = s.slice(0, -1);
		else if (last === ')' && !s.includes('(')) s = s.slice(0, -1);
		else if (last === ']' && !s.includes('[')) s = s.slice(0, -1);
		else return s;
	}
}

/** Split a plain text into text parts and link parts. The joined text equals the input. */
export function linkSegments(text: string | null | undefined, links = true): LinkSegment[] {
	if (!text) return [];
	if (!links) return [{ text }];
	const out: LinkSegment[] = [];
	let pos = 0;
	const push = (t: string) => {
		if (!t) return;
		const last = out[out.length - 1];
		if (last && !last.href) last.text += t;
		else out.push({ text: t });
	};
	for (const m of text.matchAll(CANDIDATE_RE)) {
		const start = m.index;
		// An address that follows a letter or a digit is part of a longer word.
		if (start > 0 && /[A-Za-z0-9]/.test(text.charAt(start - 1))) continue;
		const candidate = trimCandidate(m[0]);
		const href = safeHref(candidate);
		if (!href) continue;
		push(text.slice(pos, start));
		out.push({ text: candidate, href });
		pos = start + candidate.length;
	}
	push(text.slice(pos));
	return out;
}

// ---------------------------------------------------------------- folder list

export interface FolderRow {
	account: Scope;
	/** The mailbox ID. null for the Held folder before the first held message exists. */
	id: string | null;
	label: string;
	role: string | null;
	count: number;
	countKind: 'unread' | 'threads';
	readOnly: boolean;
}

const ROLE_LABELS: Record<string, string> = { inbox: 'Inbox', drafts: 'Drafts', sent: 'Sent', archive: 'Archive', junk: 'Junk', trash: 'Trash' };
const BEFORE_HELD = ['inbox', 'drafts', 'sent', 'archive', 'junk'];
const HELD = 'Held';

/**
 * Return the folder rows in the design order: Inbox, Drafts, Sent, Archive, Junk, Held, Trash, custom folders,
 * then the shared alerts Inbox. Junk shows the count of its threads. Each other folder shows the unread count.
 */
export function folderRows(data: Mailboxes | null | undefined): FolderRow[] {
	if (!data || !data.own) return [];
	const boxes = (data.own.mailboxes ?? []).filter((m) => m && ID_RE.test(m.id));
	const rows: FolderRow[] = [];
	const add = (m: (typeof boxes)[number], label: string) =>
		rows.push({
			account: 'own',
			id: m.id,
			label,
			role: m.role,
			count: m.role === 'junk' ? m.total_threads || 0 : m.unread_threads || 0,
			countKind: m.role === 'junk' ? 'threads' : 'unread',
			readOnly: false
		});
	const used = new Set<string>();
	const addRole = (role: string) => {
		const m = boxes.find((b) => b.role === role);
		if (m) {
			add(m, ROLE_LABELS[role]);
			used.add(m.id);
		}
	};
	BEFORE_HELD.forEach(addRole);
	// The ingest job puts a message that the mail server refused into the top folder "Held" (design section 5.2).
	const held = boxes.find((b) => !b.role && !b.parent_id && (b.name ?? '').trim().toLowerCase() === 'held');
	if (held) {
		add(held, HELD);
		used.add(held.id);
	} else {
		rows.push({ account: 'own', id: null, label: HELD, role: null, count: 0, countKind: 'unread', readOnly: false });
	}
	addRole('trash');
	for (const m of boxes) {
		if (used.has(m.id)) continue;
		add(m, (m.role && ROLE_LABELS[m.role]) || (m.name ?? '').trim() || '(no name)');
	}
	const inbox = data.alerts?.mailboxes?.find((m) => m && m.role === 'inbox' && ID_RE.test(m.id));
	if (inbox) {
		rows.push({ account: 'alerts', id: inbox.id, label: 'Alerts', role: 'inbox', count: inbox.unread_threads || 0, countKind: 'unread', readOnly: true });
	}
	return rows;
}

/** The accessible name of a folder row, for example "Junk, 7 threads". */
export function folderName(row: FolderRow): string {
	const parts = [row.label];
	if (row.count > 0) parts.push(row.countKind === 'threads' ? `${row.count} threads` : `${row.count} unread`);
	if (row.readOnly) parts.push('read-only');
	return parts.join(', ');
}

// ---------------------------------------------------------------- view state in the page address

export interface MailView {
	account: Scope;
	/** The mailbox ID. null means the Inbox of the account. */
	box: string | null;
	q: string;
}

/** Read the view from the page address. A value that is not valid gives the default. */
export function readView(params: Pick<URLSearchParams, 'get'>): MailView {
	const account: Scope = params.get('a') === 'alerts' ? 'alerts' : 'own';
	const box = params.get('box');
	const q = (params.get('q') ?? '').trim().slice(0, 200);
	return { account, box: account === 'own' && box && ID_RE.test(box) ? box : null, q };
}

/** Return the query text of a view, with "?" at the start, or an empty text. */
export function viewQuery(view: Partial<MailView>): string {
	const p = new URLSearchParams();
	if (view.account === 'alerts') p.set('a', 'alerts');
	if (view.box && view.account !== 'alerts') p.set('box', view.box);
	if (view.q) p.set('q', view.q);
	const s = p.toString();
	return s ? `?${s}` : '';
}

// ---------------------------------------------------------------- source folder of a thread move

/** The folder that a thread move takes messages from. "folder: null" means a search of all folders. */
export interface MoveSource {
	folder: string | null;
}

/** Return the ID of the Inbox of the own account, or null. */
export function inboxId(data: Mailboxes | null | undefined): string | null {
	const inbox = data?.own?.mailboxes?.find((m) => m && m.role === 'inbox' && ID_RE.test(m.id));
	return inbox ? inbox.id : null;
}

/**
 * Return the source folder of a thread move for one view.
 * - A folder view gives that folder.
 * - The Inbox view (no folder and no search text) gives the Inbox. Without the Inbox ID the result is null.
 *   Then the caller must not send a move, because a move with no folder moves the full thread.
 * - A search of all folders gives "folder: null".
 */
export function moveSource(view: MailView, inbox: string | null): MoveSource | null {
	if (view.account !== 'own') return null;
	if (view.box) return { folder: view.box };
	if (view.q) return { folder: null };
	return inbox ? { folder: inbox } : null;
}

// The backend rule for a thread move with no source folder (THREAD_SKIP in scout/scout/mail/service.py).
const SEARCH_SKIP = ['sent', 'drafts', 'trash', 'junk'];
const SEARCH_SKIP_TO_TRASH = ['sent', 'drafts', 'trash'];

/**
 * Return the messages that a move to the target changes. An empty list means that the move does nothing.
 * A message that is only in the target folder is not in the result.
 */
export function moveCandidates(messages: Message[], source: MoveSource | null, target: MoveTarget): Message[] {
	if (!source) return [];
	const folder = source.folder;
	const skip = target === 'trash' ? SEARCH_SKIP_TO_TRASH : SEARCH_SKIP;
	return messages.filter((m) => {
		if (folder !== null ? !m.mailbox_ids.includes(folder) : m.mailbox_roles.some((r) => skip.includes(r))) return false;
		return !(m.mailbox_ids.length === 1 && m.mailbox_roles.includes(target));
	});
}

// ---------------------------------------------------------------- small texts

export function senderText(from: Address[] | null | undefined): string {
	const first = (from ?? []).find((a) => a && (a.name || a.email));
	if (!first) return '(no sender)';
	const more = (from ?? []).length > 1 ? ` +${(from ?? []).length - 1}` : '';
	return ((first.name ?? '').trim() || first.email || '(no sender)') + more;
}

export function addressText(list: Address[] | null | undefined): string {
	return (list ?? [])
		.filter((a) => a && (a.name || a.email))
		.map((a) => (a.name && a.email ? `${a.name} <${a.email}>` : a.name || a.email || ''))
		.join(', ');
}

/** Date text of a list row: the time for today, the day for this year, the full date for an older message. */
export function listDate(value: string | null | undefined, now: Date = new Date()): string {
	if (!value) return '';
	const d = new Date(value);
	if (Number.isNaN(d.getTime())) return '';
	if (d.toDateString() === now.toDateString()) return d.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' });
	if (d.getFullYear() === now.getFullYear()) return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
	return d.toLocaleDateString('en-US', { year: 'numeric', month: 'short', day: 'numeric' });
}

export function fullDate(value: string | null | undefined): string {
	if (!value) return '';
	const d = new Date(value);
	if (Number.isNaN(d.getTime())) return '';
	return d.toLocaleString('en-US', { year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
}

export function sizeText(bytes: number | null | undefined): string {
	if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes < 0) return '';
	if (bytes < 1024) return `${bytes} B`;
	if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
	return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
