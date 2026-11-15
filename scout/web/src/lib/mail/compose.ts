// Rules of the compose screen (work package M7b). Each function is pure and returns plain data.
// No function returns HTML. Each mail value is text.
//
// The backend checks each value again (scout/scout/mail/compose.py). These rules give the person a
// clear text before a request, and they build the first text of a reply or a forward.
import { ID_RE, viewQuery, type MailView } from './text';
import type { Address, Message, Recipient } from './types';

/** Limits of the backend. The screen uses them until the limits route gives its answer. */
export const DEFAULT_LIMITS = {
	max_message_bytes: 25165824,
	max_attachments_bytes: 17825792,
	max_attachments: 20,
	max_recipients: 50,
	max_subject_chars: 998,
	max_body_bytes: 1048576,
	max_sends_per_day: 50
};
export const MAX_FILE_NAME_CHARS = 255;
const MAX_NAME_CHARS = 200;

const LOCAL_RE = /^[A-Za-z0-9!#$%&'*+/=?^_`{|}~.-]{1,64}$/;
const DOMAIN_RE = /^(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+(?:[A-Za-z]{2,63}|xn--[A-Za-z0-9-]{1,59})$/;
const TYPE_RE = /^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]{0,126}\/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]{0,126}$/;
// Control characters and the two Unicode line separators. The backend refuses them in one-line values.
// eslint-disable-next-line no-control-regex -- The rule of the backend names these characters.
const CONTROL_RE = /[\u0000-\u001f\u007f\u0085\u2028\u2029]/g;

/** Replace each control character with a space. The result is one line of text. */
export function oneLine(text: string | null | undefined): string {
	return (text ?? '').replace(CONTROL_RE, ' ');
}

/** Return true when the text is one plain mail address. The rule equals valid_address() of the backend. */
export function validAddress(email: unknown): email is string {
	if (typeof email !== 'string' || email.length > 254) return false;
	const parts = email.split('@');
	if (parts.length !== 2) return false;
	const [local, domain] = parts;
	if (!LOCAL_RE.test(local) || local.startsWith('.') || local.endsWith('.') || local.includes('..')) return false;
	return domain.length <= 253 && DOMAIN_RE.test(domain);
}

export interface ParsedRecipients {
	list: Recipient[];
	/** Each part of the text that is not a valid address. */
	bad: string[];
}

/** Split a recipient text at each comma, semicolon and line end that is not inside quotes or angle brackets. */
function splitParts(text: string): string[] {
	const out: string[] = [];
	let part = '';
	let quoted = false;
	let angle = false;
	for (const ch of text) {
		if (ch === '"') quoted = !quoted;
		else if (!quoted && ch === '<') angle = true;
		else if (!quoted && ch === '>') angle = false;
		if (!quoted && !angle && (ch === ',' || ch === ';' || ch === '\n' || ch === '\r')) {
			out.push(part);
			part = '';
		} else part += ch;
	}
	out.push(part);
	return out.map((p) => p.trim()).filter((p) => p !== '');
}

function cleanName(raw: string): string | null {
	const name = raw.replace(/"/g, '').replace(CONTROL_RE, ' ').replace(/[<>]/g, '').trim().slice(0, MAX_NAME_CHARS).trim();
	return name || null;
}

/**
 * Read the text of a recipient field. The forms are "ana@example.org", "Ana <ana@example.org>" and
 * "<ana@example.org>". A second copy of an address is removed.
 */
export function parseRecipients(text: string): ParsedRecipients {
	const list: Recipient[] = [];
	const bad: string[] = [];
	const seen = new Set<string>();
	for (const part of splitParts(text ?? '')) {
		let email = part;
		let name: string | null = null;
		const m = /^(.*)<([^<>]*)>$/.exec(part);
		if (m) {
			email = m[2].trim();
			name = cleanName(m[1]);
		}
		if (!validAddress(email)) {
			bad.push(part.slice(0, 80));
			continue;
		}
		const key = email.toLowerCase();
		if (seen.has(key)) continue;
		seen.add(key);
		list.push(name ? { email, name } : { email });
	}
	return { list, bad };
}

/** Return the text of a recipient field for a list of addresses. parseRecipients() reads this text back. */
export function formatRecipients(list: (Address | Recipient)[] | null | undefined): string {
	const out: string[] = [];
	for (const a of list ?? []) {
		if (!a || !validAddress(a.email)) continue;
		const name = a.name ? cleanName(a.name) : null;
		if (!name) out.push(a.email);
		else out.push(/[,;@]/.test(name) ? `"${name}" <${a.email}>` : `${name} <${a.email}>`);
	}
	return out.join(', ');
}

/** Return the media type for an upload. A type with a form that is not valid becomes a general type. */
export function uploadType(type: string | null | undefined): string {
	const t = (type ?? '').split(';')[0].trim();
	return TYPE_RE.test(t) ? t : 'application/octet-stream';
}

/** Return a file name that the backend accepts: one line, no path separator, 255 characters or fewer. */
export function uploadName(name: string | null | undefined): string {
	const n = (name ?? '').replace(CONTROL_RE, ' ').replace(/[/\\]/g, '_').trim();
	if (!n) return 'attachment';
	if (n.length <= MAX_FILE_NAME_CHARS) return n;
	// Keep the end of the name, because it holds the file type.
	const dot = n.lastIndexOf('.');
	const ext = dot > 0 && n.length - dot <= 12 ? n.slice(dot) : '';
	return n.slice(0, MAX_FILE_NAME_CHARS - ext.length) + ext;
}

export type ComposeMode = 'new' | 'reply' | 'all' | 'forward';

export interface ComposeTarget {
	mode: ComposeMode;
	draft: string | null;
	thread: string | null;
	msg: string | null;
}

/** Read the compose target from the page address. A value that is not valid gives a new message. */
export function readTarget(params: Pick<URLSearchParams, 'get'>): ComposeTarget {
	const id = (key: string) => {
		const v = params.get(key);
		return v && ID_RE.test(v) ? v : null;
	};
	const draft = id('draft');
	if (draft) return { mode: 'new', draft, thread: null, msg: null };
	const thread = id('thread');
	const msg = id('msg');
	const raw = params.get('mode');
	const mode: ComposeMode = raw === 'reply' || raw === 'all' || raw === 'forward' ? raw : 'new';
	if (mode === 'new' || !thread || !msg) return { mode: 'new', draft: null, thread: null, msg: null };
	return { mode, draft: null, thread, msg };
}

function prefixed(subject: string | null | undefined, prefix: 'Re' | 'Fwd', limit: number): string {
	const s = (subject ?? '').replace(CONTROL_RE, ' ').trim();
	const has = prefix === 'Re' ? /^re:/i.test(s) : /^(fwd?|fw):/i.test(s);
	return (has ? s : `${prefix}: ${s}`.trim()).slice(0, limit);
}

function addressLine(list: Address[] | null | undefined): string {
	return (list ?? [])
		.filter((a) => a && (a.name || a.email))
		.map((a) => (a.name && a.email ? `${a.name.replace(CONTROL_RE, ' ')} <${a.email}>` : (a.name || a.email || '').replace(CONTROL_RE, ' ')))
		.join(', ');
}

function dateLine(value: string | null | undefined): string {
	if (!value) return '';
	const d = new Date(value);
	if (Number.isNaN(d.getTime())) return '';
	return d.toLocaleString('en-US', { year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
}

/** Put "> " before each line of the text. */
export function quoteText(text: string | null | undefined): string {
	const lines = (text ?? '').replace(/\r\n?/g, '\n').replace(/\n+$/, '').split('\n');
	return lines.map((l) => (l === '' ? '>' : l.startsWith('>') ? `>${l}` : `> ${l}`)).join('\n');
}

export interface Prefill {
	to: string;
	cc: string;
	subject: string;
	body: string;
}

function valid(list: Address[] | null | undefined): Address[] {
	return (list ?? []).filter((a) => a && validAddress(a.email));
}

/**
 * Build the first values of a reply, a reply to all or a forward.
 *
 * - Reply: to the Reply-To addresses, or to the sender. A reply to an own message goes to its recipients.
 * - Reply to all: also the other To addresses, and the Cc addresses in Cc. The own address is removed.
 * - Forward: no recipient. The text starts with the header block of the source message.
 * The quoted text stays in the limit of the message text.
 */
export function prefill(mode: ComposeMode, source: Message, ownAddress: string | null, limits = DEFAULT_LIMITS): Prefill {
	const own = (ownAddress ?? '').toLowerCase();
	const notOwn = (a: Address) => (a.email ?? '').toLowerCase() !== own;
	const room = Math.floor(limits.max_body_bytes / 8);
	let text = source.body_text ?? '';
	let cut = source.body_truncated;
	if (text.length > room) {
		text = text.slice(0, room);
		cut = true;
	}
	const cutNote = cut ? '\n[The end of the message is cut.]' : '';
	if (mode === 'forward') {
		const head = ['---------- Forwarded message ----------', `From: ${addressLine(source.from)}`];
		const date = dateLine(source.sent_at || source.received_at);
		if (date) head.push(`Date: ${date}`);
		head.push(`Subject: ${(source.subject ?? '').replace(CONTROL_RE, ' ')}`);
		if (source.to?.length) head.push(`To: ${addressLine(source.to)}`);
		if (source.cc?.length) head.push(`Cc: ${addressLine(source.cc)}`);
		return { to: '', cc: '', subject: prefixed(source.subject, 'Fwd', limits.max_subject_chars), body: `\n\n${head.join('\n')}\n\n${text}${cutNote}` };
	}
	const from = valid(source.from);
	const fromOwn = own !== '' && from.some((a) => !notOwn(a));
	const replyTo = valid(source.reply_to);
	let to = fromOwn ? valid(source.to) : replyTo.length ? replyTo : from;
	let cc: Address[] = [];
	if (mode === 'all') {
		if (!fromOwn) to = [...to, ...valid(source.to).filter(notOwn)];
		cc = valid(source.cc).filter(notOwn);
	}
	// A reply to a message from the own address to the own address keeps that address.
	const others = to.filter(notOwn);
	if (others.length) to = others;
	const seen = new Set<string>();
	const unique = (list: Address[]) =>
		list.filter((a) => {
			const key = (a.email ?? '').toLowerCase();
			if (seen.has(key)) return false;
			seen.add(key);
			return true;
		});
	to = unique(to).slice(0, limits.max_recipients);
	cc = unique(cc).slice(0, Math.max(0, limits.max_recipients - to.length));
	const who = addressLine(source.from.slice(0, 1)) || 'the sender';
	const date = dateLine(source.sent_at || source.received_at);
	const intro = date ? `On ${date}, ${who} wrote:` : `${who} wrote:`;
	const quote = text ? `\n\n${intro}\n${quoteText(text)}${cutNote}` : '';
	return { to: formatRecipients(to), cc: formatRecipients(cc), subject: prefixed(source.subject, 'Re', limits.max_subject_chars), body: quote };
}

/** Return the error text for the recipient fields before a send, or an empty text. */
export function recipientError(fields: { to: string; cc: string; bcc: string }, maxRecipients: number): string {
	const labels: [string, string][] = [
		['To', fields.to],
		['Cc', fields.cc],
		['Bcc', fields.bcc]
	];
	const seen = new Set<string>();
	for (const [label, text] of labels) {
		const parsed = parseRecipients(text);
		if (parsed.bad.length) return `${label}: "${parsed.bad[0]}" is not a mail address.`;
		parsed.list.forEach((r) => seen.add(r.email.toLowerCase()));
	}
	if (seen.size === 0) return 'Add a recipient.';
	if (seen.size > maxRecipients) return `A message can have ${maxRecipients} recipients at most.`;
	return '';
}

/** Return the query text of a compose address: the view to go back to and the compose values. */
export function composeQuery(view: Partial<MailView>, values: Record<string, string> = {}): string {
	const p = new URLSearchParams(viewQuery(view));
	for (const [key, value] of Object.entries(values)) p.set(key, value);
	const s = p.toString();
	return s ? `?${s}` : '';
}
