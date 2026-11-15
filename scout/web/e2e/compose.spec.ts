// M7b browser checks: the compose screen (design subsystem-mail.md sections 9.1 and M7b).
//
// Acceptance checks:
// 1. A draft survives a page reload with text, recipients and attachment.
// 2. An attachment at the compose limit arrives with an equal SHA-256.
//    The design names 18 MiB. The relay contract of M4 gives 17 MiB (17,825,792 bytes) for the attachments of
//    one message. So the test uses the contract limit, and an 18 MiB file gets a clear text and no request.
// 3. Two fast clicks on "Send" give one message.
// 4. Delete moves to Trash. A delete in Trash removes the message.
// Other rules: one save at a time, the reply source goes only with the first save, each mail value is text,
// no mail data in the browser storage, 44-pixel controls and no horizontal scroll at 390 pixels.
import { expect, test, type BrowserContext, type Page, type Route } from '@playwright/test';
import { createHash, randomBytes } from 'node:crypto';
import { cspViolations, expectOnlyAllowedHosts, guardNetwork, mockApi, noHorizontalScroll, recordCsp } from './helpers';
import { composeQuery, DEFAULT_LIMITS, formatRecipients, parseRecipients, prefill, quoteText, readTarget, recipientError, uploadName, uploadType, validAddress } from '../src/lib/mail/compose';
import type { Message } from '../src/lib/mail/types';

const HOSTILE = '<img src=x onerror="window.__pwned=1"><script>window.__pwned=1</script>';
const OWN = 'owner@scoutguide.net';
const LIMIT = 17825792;

function box(id: string, name: string, role: string | null) {
	return { id, name, role, parent_id: null, sort_order: 0, total_emails: 0, unread_emails: 0, total_threads: 0, unread_threads: 0 };
}

const BOXES = {
	own: { address: OWN, read_only: false, mailboxes: [box('bIn', 'Inbox', 'inbox'), box('bDr', 'Drafts', 'drafts'), box('bSe', 'Sent', 'sent'), box('bTr', 'Trash', 'trash')] },
	alerts: { address: 'alerts@scoutguide.net', read_only: true, mailboxes: [box('aIn', 'Inbox', 'inbox')] }
};

function message(id: string, over: Partial<Message> = {}): Message {
	return {
		id,
		thread_id: 't1',
		mailbox_ids: ['bIn'],
		mailbox_roles: ['inbox'],
		unread: false,
		flagged: false,
		from: [{ name: 'Ana Agent', email: 'ana@example.org' }],
		to: [
			{ name: 'Owner', email: OWN },
			{ name: null, email: 'ben@example.net' }
		],
		cc: [{ name: 'Doe, Cy', email: 'cy@example.com' }],
		reply_to: [],
		subject: 'Roof report',
		sent_at: '2026-11-14T15:29:00Z',
		received_at: '2026-11-14T15:30:00Z',
		message_id: ['m1@example.org'],
		in_reply_to: [],
		preview: 'Preview',
		body_text: 'Line one.\n\n> older\nLine two.',
		body_truncated: false,
		has_html: false,
		attachments: [],
		...over
	};
}

interface StoredDraft {
	draft_id: string;
	to: { name: string | null; email: string }[];
	cc: { name: string | null; email: string }[];
	bcc: { name: string | null; email: string }[];
	subject: string;
	body_text: string;
	attachments: { blob_id: string; name: string; type: string; size: number }[];
	send_state: string | null;
}

interface Mock {
	drafts: Map<string, StoredDraft>;
	blobs: Map<string, { sha: string; size: number; type: string }>;
	/** Blob IDs of the upload route that no draft has stored yet. */
	uploadBlobs: Set<string>;
	saves: Record<string, unknown>[];
	sends: string[];
	sentMessages: string[];
	uploads: { type: string; size: number; csrf: string | null }[];
	deletes: string[];
	moves: { path: string; body: unknown }[];
	threads: Record<string, { account: string; thread_id: string; read_only: boolean; messages: Message[] }>;
	saveDelay: number;
	sendDelay: number;
	/** Answers of the send route, in order. The default is a real send. */
	sendPlan: (number | 'sending' | '502-claimed')[];
	failSave: number | null;
	/** Status for a save with no replace_id. A save with replace_id is not changed. */
	failFresh: number | null;
	n: number;
	parts: number;
}

function people(list: unknown): { name: string | null; email: string }[] {
	return ((list as { email: string; name?: string | null }[]) ?? []).map((a) => ({ name: a.name ?? null, email: a.email }));
}

/**
 * A mail API with a draft store. A save makes a new draft ID and removes the earlier draft, as the backend does.
 *
 * Blob rules (RFC 8620 section 6, more strict than a real server, so each test finds an old blob ID):
 * - A stored attachment part gets a new blob ID.
 * - The blob of an upload is gone after the first draft stored it.
 * - The part blobs of a removed draft are gone.
 */
async function mockCompose(ctx: BrowserContext, over: Partial<Mock> = {}): Promise<Mock> {
	const m: Mock = {
		drafts: new Map(),
		blobs: new Map(),
		uploadBlobs: new Set(),
		saves: [],
		sends: [],
		sentMessages: [],
		uploads: [],
		deletes: [],
		moves: [],
		threads: {
			t1: { account: 'own', thread_id: 't1', read_only: false, messages: [message('m1'), message('m2', { from: [{ name: HOSTILE, email: 'bad@example.org' }], subject: HOSTILE, body_text: HOSTILE, attachments: [{ part_id: '2', name: 'plan.pdf', type: 'application/pdf', size: 2048 }] })] },
			ta: { account: 'alerts', thread_id: 'ta', read_only: true, messages: [message('ma', { thread_id: 'ta', mailbox_ids: ['aIn'], subject: 'New listing alert', from: [{ name: 'Portal', email: 'alerts@example.org' }], to: [{ name: null, email: 'alerts@scoutguide.net' }], cc: [] })] },
			tt: {
				account: 'own',
				thread_id: 'tt',
				read_only: false,
				messages: [message('x1', { thread_id: 'tt', mailbox_ids: ['bTr'], mailbox_roles: ['trash'], subject: 'Old' }), message('x2', { thread_id: 'tt', mailbox_ids: ['bTr'], mailbox_roles: ['trash'], subject: 'Old' })]
			}
		},
		saveDelay: 0,
		sendDelay: 0,
		sendPlan: [],
		failSave: null,
		failFresh: null,
		n: 0,
		parts: 0,
		...over
	};
	await ctx.route(/\/api\/mail\//, async (route: Route) => {
		const req = route.request();
		const url = new URL(req.url());
		const path = url.pathname;
		const method = req.method();
		const json = (status: number, body: unknown) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
		const csrf = req.headers()['x-csrf-token'] ?? null;
		// The test origin is http, so it has no __Host- cookie. The header exists with an empty value.
		if (method !== 'GET' && csrf === null) return json(403, { detail: 'The CSRF token is missing.' });
		if (path === '/api/mail/mailboxes') return json(200, BOXES);
		if (path === '/api/mail/compose/limits') return json(200, DEFAULT_LIMITS);
		if (path === '/api/mail/uploads' && method === 'POST') {
			const data = req.postDataBuffer() ?? Buffer.alloc(0);
			const type = req.headers()['content-type'] ?? '';
			m.uploads.push({ type, size: data.length, csrf });
			if (data.length > LIMIT) return json(413, { detail: 'The file is larger than the limit.' });
			const id = `blob${++m.n}`;
			m.blobs.set(id, { sha: createHash('sha256').update(data).digest('hex'), size: data.length, type });
			m.uploadBlobs.add(id);
			return json(200, { blob_id: id, size: data.length, type });
		}
		if (path === '/api/mail/drafts' && method === 'POST') {
			const body = req.postDataJSON() as Record<string, unknown>;
			m.saves.push(body);
			if (m.saveDelay) await new Promise((r) => setTimeout(r, m.saveDelay));
			if (m.failSave) return json(m.failSave, { detail: 'The mail server is not available.' });
			const replace = body.replace_id as string | undefined;
			if (m.failFresh && !replace) return json(m.failFresh, { detail: 'The mail server is not available.' });
			if (replace) {
				const old = m.drafts.get(replace);
				if (!old) return json(404, { detail: 'The draft does not exist in this account.' });
				if (old.send_state === 'sending' || old.send_state === 'sent') return json(409, { detail: 'The draft is in the send step. It cannot change.' });
			}
			const sentFiles = (body.attachments as { blob_id: string; name: string; type: string }[]) ?? [];
			if (sentFiles.some((a) => !m.blobs.has(a.blob_id))) return json(400, { detail: 'An attachment does not exist on the mail server. Upload the file again.' });
			const attachments = [];
			for (const a of sentFiles) {
				const blob = m.blobs.get(a.blob_id)!;
				const part = `part${++m.parts}`;
				m.blobs.set(part, blob);
				attachments.push({ ...a, blob_id: part, size: blob.size });
			}
			for (const a of sentFiles) if (m.uploadBlobs.delete(a.blob_id)) m.blobs.delete(a.blob_id);
			const id = `d${++m.n}`;
			m.drafts.set(id, { draft_id: id, to: people(body.to), cc: people(body.cc), bcc: people(body.bcc), subject: String(body.subject ?? ''), body_text: String(body.body ?? ''), attachments, send_state: null });
			if (replace) {
				for (const a of m.drafts.get(replace)!.attachments) m.blobs.delete(a.blob_id);
				m.drafts.delete(replace);
			}
			return json(200, { draft_id: id, size: 1000, attachments_bytes: attachments.reduce((s, a) => s + a.size, 0), attachments, saved_at: '2026-11-15T10:00:00Z' });
		}
		const draftPath = /^\/api\/mail\/drafts\/([A-Za-z0-9_-]+)$/.exec(path);
		if (draftPath) {
			const d = m.drafts.get(draftPath[1]);
			if (!d) return json(404, { detail: 'The draft does not exist in this account.' });
			if (method === 'DELETE') {
				m.deletes.push(path);
				for (const a of d.attachments) m.blobs.delete(a.blob_id);
				m.drafts.delete(d.draft_id);
				return json(200, { deleted: [d.draft_id] });
			}
			return json(200, { ...d, attachments_bytes: d.attachments.reduce((s, a) => s + a.size, 0), size: 1000, in_reply_to: [], saved_at: '2026-11-15T10:00:00Z' });
		}
		if (path === '/api/mail/send' && method === 'POST') {
			const id = (req.postDataJSON() as { draft_id: string }).draft_id;
			m.sends.push(id);
			if (m.sendDelay) await new Promise((r) => setTimeout(r, m.sendDelay));
			const plan = m.sendPlan.shift();
			if (typeof plan === 'number') return json(plan, { detail: plan === 429 ? 'The send limit is 50 messages in 24 hours. The message was not sent. The draft is saved.' : 'The mail server returned an error.' });
			const d = m.drafts.get(id);
			if (!d) return json(404, { detail: 'The draft does not exist in this account.' });
			if (plan === '502-claimed') {
				// The backend has the send claim, but the mail server gave no result.
				d.send_state = 'sending';
				return json(502, { detail: 'The mail server returned an error.' });
			}
			if (plan === 'sending') {
				d.send_state = 'sending';
				return json(200, { status: 'sending', duplicate: true, email_id: id });
			}
			// The backend sends a draft one time only.
			if (d.send_state === 'sent') return json(200, { status: 'sent', duplicate: true, email_id: id });
			d.send_state = 'sent';
			m.sentMessages.push(id);
			return json(200, { status: 'sent', duplicate: false, email_id: id });
		}
		const msgPath = /^\/api\/mail\/messages\/([A-Za-z0-9_-]+)$/.exec(path);
		if (msgPath && method === 'DELETE') {
			m.deletes.push(path);
			return json(200, { deleted: [msgPath[1]] });
		}
		if (method === 'POST') {
			if (path.endsWith('/move')) {
				m.moves.push({ path, body: req.postDataJSON() });
				// The answer has the form of the backend. The thread view reads "moved".
				return json(200, { moved: ['m1'], mailbox_id: 'bX', role: null });
			}
			return json(200, { updated: [] });
		}
		if (path === '/api/mail/threads') {
			const mailbox = url.searchParams.get('mailbox');
			const threads =
				mailbox === 'bDr'
					? [...m.drafts.values()].map((d) => ({ thread_id: `t-${d.draft_id}`, email_id: d.draft_id, subject: d.subject, from: [{ name: 'Owner', email: OWN }], preview: d.body_text.slice(0, 50), received_at: '2026-11-15T10:00:00Z', unread: false, flagged: false, message_count: 1, has_attachment: d.attachments.length > 0 }))
					: [];
			return json(200, { account: 'own', mailbox_id: mailbox, query: null, position: 0, total: threads.length, threads });
		}
		const threadPath = /^\/api\/mail\/threads\/([A-Za-z0-9_-]+)$/.exec(path);
		if (threadPath && m.threads[threadPath[1]]) {
			const t = m.threads[threadPath[1]];
			if ((url.searchParams.get('account') ?? 'own') !== t.account) return json(404, { detail: 'The thread does not exist in this account.' });
			return json(200, t);
		}
		return json(404, { detail: 'The thread does not exist in this account.' });
	});
	return m;
}

async function setup(page: Page, context: BrowserContext, baseURL: string, over: Partial<Mock> = {}) {
	await recordCsp(page);
	await mockApi(context);
	const mail = await mockCompose(context, over);
	const net = await guardNetwork(context, baseURL, 'mock');
	return { mail, net };
}

async function expectTouchTargets(page: Page) {
	const small = await page.evaluate(() => {
		const out: string[] = [];
		for (const el of document.querySelectorAll<HTMLElement>('main a, main button, main input:not([type="file"]), main textarea')) {
			const r = el.getBoundingClientRect();
			if (r.width === 0 && r.height === 0) continue;
			if (el.closest('[data-mail-text]')) continue;
			if (r.height < 43.5 || r.width < 43.5) out.push(`${el.tagName} ${el.textContent?.trim().slice(0, 20)} ${Math.round(r.width)}x${Math.round(r.height)}`);
		}
		return out;
	});
	expect(small).toEqual([]);
}

async function expectNoScriptRun(page: Page) {
	expect(await page.evaluate(() => (window as unknown as { __pwned?: number }).__pwned)).toBeUndefined();
	expect(await page.locator('main img, main iframe, main script, main object, main embed').count()).toBe(0);
}

const status = (page: Page) => page.getByRole('status');
const field = (page: Page, name: string) => page.getByLabel(name, { exact: true });

async function saved(page: Page) {
	await expect(status(page)).toHaveText('Saved');
}

// ---------------------------------------------------------------- compose rules (no browser)

test.describe('compose rules', () => {
	test('a recipient text gives addresses, names and the parts that are not valid', () => {
		const r = parseRecipients('ana@example.org, Ben B <ben@example.net>; "Doe, Cy" <cy@example.com>\n<dee@example.org>, ANA@example.org');
		expect(r.bad).toEqual([]);
		expect(r.list).toEqual([{ email: 'ana@example.org' }, { email: 'ben@example.net', name: 'Ben B' }, { email: 'cy@example.com', name: 'Doe, Cy' }, { email: 'dee@example.org' }]);
		const bad = parseRecipients('ana@, x@y, Ana <ana@example.org> junk, ok@example.org, a b@example.org, ü@example.org');
		expect(bad.list).toEqual([{ email: 'ok@example.org' }]);
		expect(bad.bad).toHaveLength(5);
		expect(parseRecipients('  ,; ')).toEqual({ list: [], bad: [] });
	});

	test('the address rule equals the rule of the backend', () => {
		for (const ok of ['a@example.org', 'a.b+c@sub.example.co.uk', "o'neil@example.org", 'x@xn--bcher-kva.example']) expect(validAddress(ok), ok).toBe(true);
		for (const bad of ['', 'a', 'a@b', '@example.org', 'a@@example.org', '.a@example.org', 'a.@example.org', 'a..b@example.org', 'a@-x.org', 'a@example.org\n', 'a b@example.org', 'a@exa mple.org', '<a@example.org>', `${'a'.repeat(65)}@example.org`, null, 5]) {
			expect(validAddress(bad), String(bad)).toBe(false);
		}
	});

	test('a formatted recipient list reads back to the same list', () => {
		const list = [
			{ name: 'Doe, Cy', email: 'cy@example.com' },
			{ name: null, email: 'ana@example.org' },
			{ name: 'Ben "B" <x>', email: 'ben@example.net' },
			{ name: 'bad', email: 'not an address' }
		];
		const text = formatRecipients(list);
		expect(text).toBe('"Doe, Cy" <cy@example.com>, ana@example.org, Ben B x <ben@example.net>');
		expect(parseRecipients(text).list).toEqual([{ email: 'cy@example.com', name: 'Doe, Cy' }, { email: 'ana@example.org' }, { email: 'ben@example.net', name: 'Ben B x' }]);
	});

	test('a reply goes to the sender and quotes the text', () => {
		const p = prefill('reply', message('m1'), OWN);
		expect(p.to).toBe('Ana Agent <ana@example.org>');
		expect(p.cc).toBe('');
		expect(p.subject).toBe('Re: Roof report');
		expect(p.body.startsWith('\n\nOn ')).toBe(true);
		expect(p.body).toContain('Ana Agent <ana@example.org> wrote:\n> Line one.\n>\n>> older\n> Line two.');
		// Reply-To wins. A second "Re:" is not added.
		const r = prefill('reply', message('m1', { reply_to: [{ name: null, email: 'list@example.org' }], subject: 'RE: Roof report' }), OWN);
		expect(r.to).toBe('list@example.org');
		expect(r.subject).toBe('RE: Roof report');
	});

	test('a reply to all keeps the other recipients and removes the own address', () => {
		const p = prefill('all', message('m1'), OWN.toUpperCase());
		expect(p.to).toBe('Ana Agent <ana@example.org>, ben@example.net');
		expect(p.cc).toBe('"Doe, Cy" <cy@example.com>');
		// A reply to an own sent message goes to its recipients.
		const own = prefill('all', message('m1', { from: [{ name: 'Owner', email: OWN }], to: [{ name: null, email: 'ben@example.net' }] }), OWN);
		expect(own.to).toBe('ben@example.net');
		expect(own.cc).toBe('"Doe, Cy" <cy@example.com>');
		// An address that is not valid is not copied.
		const bad = prefill('reply', message('m1', { from: [{ name: 'X', email: 'x@localhost' }] }), OWN);
		expect(bad.to).toBe('');
	});

	test('a forward has no recipient and starts with the header block', () => {
		const p = prefill('forward', message('m1', { body_truncated: true }), OWN);
		expect(p.to).toBe('');
		expect(p.subject).toBe('Fwd: Roof report');
		expect(p.body).toContain('---------- Forwarded message ----------\nFrom: Ana Agent <ana@example.org>\nDate: ');
		expect(p.body).toContain('Subject: Roof report\nTo: Owner <owner@scoutguide.net>, ben@example.net\nCc: Doe, Cy <cy@example.com>\n\nLine one.');
		expect(p.body.endsWith('[The end of the message is cut.]')).toBe(true);
		// A header value with a line break stays one line.
		const evil = prefill('forward', message('m1', { subject: 'A\nBcc: x@example.org' }), OWN);
		expect(evil.subject).toBe('Fwd: A Bcc: x@example.org');
		expect(evil.body).toContain('Subject: A Bcc: x@example.org\n');
	});

	test('a long source text is cut to stay in the text limit', () => {
		const p = prefill('reply', message('m1', { body_text: 'x'.repeat(400_000) }), OWN);
		expect(new TextEncoder().encode(p.body).length).toBeLessThan(DEFAULT_LIMITS.max_body_bytes / 2);
		expect(p.body).toContain('[The end of the message is cut.]');
		expect(quoteText('a\r\nb\n\n')).toBe('> a\n> b');
	});

	test('the page address gives the compose target, and a bad value gives a new message', () => {
		const t = (q: string) => readTarget(new URLSearchParams(q));
		expect(t('draft=d1&thread=t1&msg=m1&mode=reply')).toEqual({ mode: 'new', draft: 'd1', thread: null, msg: null });
		expect(t('thread=t1&msg=m1&mode=all')).toEqual({ mode: 'all', draft: null, thread: 't1', msg: 'm1' });
		for (const q of ['', 'mode=reply', 'thread=t1&mode=reply', 'thread=t1&msg=m1&mode=evil', 'thread=../x&msg=m1&mode=reply', 'draft=a/b']) {
			expect(t(q), q).toEqual({ mode: 'new', draft: null, thread: null, msg: null });
		}
		expect(composeQuery({ account: 'own', box: 'bDr' }, { draft: 'd1' })).toBe('?box=bDr&draft=d1');
		expect(composeQuery({ account: 'alerts' }, { thread: 't', msg: 'm', mode: 'reply' })).toBe('?a=alerts&thread=t&msg=m&mode=reply');
		expect(composeQuery({})).toBe('');
	});

	test('a file name and a media type get a form that the backend accepts', () => {
		expect(uploadType('application/pdf')).toBe('application/pdf');
		expect(uploadType('text/plain; charset=utf-8')).toBe('text/plain');
		for (const bad of ['', null, 'pdf', 'text/html\r\nX-Evil: 1', 'a/b/c']) expect(uploadType(bad)).toBe('application/octet-stream');
		expect(uploadName('a/b\\c\n.pdf')).toBe('a_b_c .pdf');
		expect(uploadName('')).toBe('attachment');
		const long = uploadName(`${'n'.repeat(400)}.pdf`);
		expect(long).toHaveLength(255);
		expect(long.endsWith('.pdf')).toBe(true);
	});

	test('the send check names the first bad recipient', () => {
		expect(recipientError({ to: '', cc: '', bcc: '' }, 50)).toBe('Add a recipient.');
		expect(recipientError({ to: 'a@example.org', cc: 'nobody', bcc: '' }, 50)).toBe('Cc: "nobody" is not a mail address.');
		expect(recipientError({ to: '', cc: '', bcc: 'a@example.org' }, 50)).toBe('');
		const many = Array.from({ length: 51 }, (_, i) => `p${i}@example.org`).join(',');
		expect(recipientError({ to: many, cc: '', bcc: '' }, 50)).toBe('A message can have 50 recipients at most.');
	});
});

// ---------------------------------------------------------------- acceptance check 1

test('a draft survives a page reload with text, recipients and attachment', async ({ page, context, baseURL }) => {
	const { mail, net } = await setup(page, context, baseURL!);
	await page.goto('/mail');
	await page.getByRole('link', { name: 'Write' }).click();
	await expect(page).toHaveURL(/\/mail\/compose$/);
	await expect(page.getByRole('heading', { name: 'New message' })).toBeVisible();
	await expect(page.getByText(OWN)).toBeVisible();
	// An empty screen saves nothing.
	await page.waitForTimeout(1500);
	expect(mail.saves).toEqual([]);

	await field(page, 'To').fill('Ana Agent <ana@example.org>, ben@example.net');
	await page.getByRole('button', { name: 'Cc Bcc' }).click();
	await field(page, 'Cc').fill('"Doe, Cy" <cy@example.com>');
	await field(page, 'Bcc').fill('dee@example.org');
	await field(page, 'Subject').fill(`Offer ${HOSTILE}`);
	await field(page, 'Message').fill(`First line.\n\n${HOSTILE}\nLast line.`);
	const bytes = randomBytes(300_000);
	await page.getByTestId('files').setInputFiles({ name: 'plan <b>.pdf', mimeType: 'application/pdf', buffer: bytes });
	const files = page.getByRole('region', { name: 'Attachments' });
	await expect(files.getByRole('listitem')).toContainText('plan <b>.pdf');
	await saved(page);
	// The page address names the newest draft.
	await expect.poll(() => mail.drafts.size).toBe(1);
	const id = [...mail.drafts.keys()][0];
	await expect(page).toHaveURL(new RegExp(`/mail/compose\\?draft=${id}$`));

	await page.reload();
	await expect(page.getByRole('heading', { name: 'Draft' })).toBeVisible();
	await expect(field(page, 'To')).toHaveValue('Ana Agent <ana@example.org>, ben@example.net');
	await expect(field(page, 'Cc')).toHaveValue('"Doe, Cy" <cy@example.com>');
	await expect(field(page, 'Bcc')).toHaveValue('dee@example.org');
	await expect(field(page, 'Subject')).toHaveValue(`Offer ${HOSTILE}`);
	await expect(field(page, 'Message')).toHaveValue(`First line.\n\n${HOSTILE}\nLast line.`);
	await expect(files.getByRole('listitem')).toHaveCount(1);
	await expect(files.getByRole('listitem')).toContainText('plan <b>.pdf');
	await expect(files.getByRole('listitem')).toContainText('293 KB');
	// The stored file is the uploaded file.
	const stored = mail.drafts.get(id)!;
	expect(mail.blobs.get(stored.attachments[0].blob_id)!.sha).toBe(createHash('sha256').update(bytes).digest('hex'));
	// A reload alone saves nothing. A change after the reload replaces the same draft.
	const before = mail.saves.length;
	await page.waitForTimeout(1500);
	expect(mail.saves.length).toBe(before);
	await field(page, 'Message').pressSequentially(' More.');
	await saved(page);
	expect(mail.saves[mail.saves.length - 1].replace_id).toBe(id);
	expect(mail.drafts.size).toBe(1);
	expect((mail.saves[mail.saves.length - 1].attachments as unknown[]).length).toBe(1);

	await expectNoScriptRun(page);
	await expectTouchTargets(page);
	await noHorizontalScroll(page);
	expect(await cspViolations(page)).toEqual([]);
	expectOnlyAllowedHosts(net, baseURL!);
	// The screen stores no mail data in the browser.
	const store = await page.evaluate(async () => {
		const dump = (s: Storage) => Object.fromEntries(Object.keys(s).map((k) => [k, s.getItem(k) ?? '']));
		const dbs = 'databases' in indexedDB ? (await indexedDB.databases()).map((d) => d.name ?? '') : [];
		return JSON.stringify({ local: dump(localStorage), session: dump(sessionStorage), dbs });
	});
	for (const word of ['ana@example.org', 'First line', 'Offer', 'plan', 'blob']) expect(store).not.toContain(word);
});

test('the saves run one at a time and each save replaces the newest draft', async ({ page, context, baseURL }) => {
	const { mail } = await setup(page, context, baseURL!, { saveDelay: 700 });
	await page.goto('/mail/compose');
	await field(page, 'Subject').fill('One');
	// The first save starts after the wait time. More text arrives during the save.
	await expect.poll(() => mail.saves.length).toBe(1);
	await field(page, 'Message').fill('Two');
	await page.waitForTimeout(300);
	await field(page, 'To').fill('ana@example.org');
	await saved(page);
	await expect.poll(() => mail.drafts.size).toBe(1);
	expect(mail.saves.length).toBeGreaterThanOrEqual(2);
	expect(mail.saves[0].replace_id).toBeUndefined();
	// Each later save names the draft of the save before it.
	for (let i = 1; i < mail.saves.length; i++) expect(mail.saves[i].replace_id).toBe(`d${i}`);
	const last = [...mail.drafts.values()][0];
	expect(last.subject).toBe('One');
	expect(last.body_text).toBe('Two');
	expect(last.to).toEqual([{ name: null, email: 'ana@example.org' }]);
});

// ---------------------------------------------------------------- acceptance check 2

test('an attachment at the limit arrives with an equal SHA-256, and a larger file gets a clear text', async ({ page, context, baseURL }, info) => {
	test.skip(info.project.name !== 'desktop', 'One run of the large upload is sufficient.');
	test.setTimeout(120_000);
	const { mail } = await setup(page, context, baseURL!);
	await page.goto('/mail/compose');
	await field(page, 'To').fill('ana@example.org');
	// 18 MiB: above the limit. The screen sends no request.
	await page.getByTestId('files').setInputFiles({ name: 'too-large.zip', mimeType: 'application/zip', buffer: Buffer.alloc(18 * 1024 * 1024, 7) });
	await expect(page.getByRole('alert')).toHaveText('"too-large.zip" is too large. The attachments of one message can have 17 MiB in total.');
	expect(mail.uploads).toEqual([]);
	// Exactly the limit: 17,825,792 bytes.
	const bytes = randomBytes(LIMIT);
	const sha = createHash('sha256').update(bytes).digest('hex');
	await page.getByTestId('files').setInputFiles({ name: 'house-video.mp4', mimeType: 'video/mp4', buffer: bytes });
	await expect(page.getByRole('alert')).toHaveCount(0);
	await expect.poll(() => mail.uploads.length, { timeout: 60_000 }).toBe(1);
	await saved(page);
	expect(mail.uploads[0]).toMatchObject({ type: 'video/mp4', size: LIMIT });
	expect(mail.uploads[0].csrf).not.toBeNull();
	const draft = [...mail.drafts.values()][0];
	expect(draft.attachments).toHaveLength(1);
	expect(draft.attachments[0]).toMatchObject({ name: 'house-video.mp4', type: 'video/mp4', size: LIMIT });
	expect(mail.blobs.get(draft.attachments[0].blob_id)!.sha).toBe(sha);
	// One more byte is above the limit of the message.
	await page.getByTestId('files').setInputFiles({ name: 'one.txt', mimeType: 'text/plain', buffer: Buffer.from('x') });
	await expect(page.getByRole('alert')).toContainText('"one.txt" is too large.');
	expect(mail.uploads).toHaveLength(1);
	await expect(page.getByRole('region', { name: 'Attachments' })).toContainText('17.0 MB of 17 MiB');
});

test('an empty file, a failed upload and a removed file', async ({ page, context, baseURL }) => {
	const { mail } = await setup(page, context, baseURL!);
	await page.goto('/mail/compose');
	const files = page.getByRole('region', { name: 'Attachments' });
	await page.getByTestId('files').setInputFiles({ name: 'empty.txt', mimeType: 'text/plain', buffer: Buffer.alloc(0) });
	await expect(files.getByRole('alert')).toHaveText('"empty.txt" is empty.');
	expect(mail.uploads).toEqual([]);
	// A media type with a bad form goes as a general type.
	await page.getByTestId('files').setInputFiles({ name: 'a.bin', mimeType: 'weird', buffer: Buffer.from('abc') });
	await saved(page);
	expect(mail.uploads[0].type).toBe('application/octet-stream');
	// A failed upload shows the error text in its row. The draft does not get the file.
	await context.route(/\/api\/mail\/uploads$/, (route) => route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ detail: 'The mail server is not available.' }) }));
	await page.getByTestId('files').setInputFiles({ name: 'b.bin', mimeType: 'application/zip', buffer: Buffer.from('abcd') });
	await expect(files.getByRole('listitem').nth(1)).toContainText('The mail server is not available.');
	await expect(page.getByRole('button', { name: 'Send' })).toBeEnabled();
	await files.getByRole('button', { name: 'Remove b.bin' }).click();
	await expect(files.getByRole('listitem')).toHaveCount(1);
	// "Remove" takes the stored file out of the draft.
	await files.getByRole('button', { name: 'Remove a.bin' }).click();
	await expect(files.getByRole('listitem')).toHaveCount(0);
	await saved(page);
	await expect.poll(() => [...mail.drafts.values()][0].attachments.length).toBe(0);
	await expectTouchTargets(page);
});

// ---------------------------------------------------------------- acceptance check 3

test('two fast clicks on "Send" give one message', async ({ page, context, baseURL }) => {
	const { mail } = await setup(page, context, baseURL!, { sendDelay: 400, saveDelay: 200 });
	await page.goto('/mail/compose');
	await field(page, 'To').fill('ana@example.org');
	await field(page, 'Subject').fill('Hello');
	await field(page, 'Message').fill('Text.');
	const send = page.getByRole('button', { name: 'Send' });
	// Two clicks in one task, then two more clicks during the save and the send.
	await send.evaluate((b: HTMLButtonElement) => {
		b.click();
		b.click();
	});
	await send.click({ force: true, timeout: 2000 }).catch(() => {});
	await send.dblclick({ force: true, timeout: 2000 }).catch(() => {});
	await expect(page.getByRole('heading', { name: 'Sent' })).toBeVisible();
	expect(mail.sends).toHaveLength(1);
	expect(mail.sentMessages).toHaveLength(1);
	// The send names the draft of the last save. The save ran immediately before the send.
	const lastSave = mail.saves.length;
	expect(mail.sends[0]).toBe(`d${lastSave}`);
	expect(mail.drafts.size).toBe(1);
	await page.waitForTimeout(600);
	expect(mail.sends).toHaveLength(1);
	// No save runs after the send.
	expect(mail.saves.length).toBe(lastSave);
	await page.getByRole('link', { name: 'Back to mail' }).click();
	await expect(page).toHaveURL(/\/mail$/);
});

test('a send with no recipient or with a bad address sends no request', async ({ page, context, baseURL }) => {
	const { mail } = await setup(page, context, baseURL!);
	await page.goto('/mail/compose');
	await field(page, 'Subject').fill('Hello');
	await page.getByRole('button', { name: 'Send' }).click();
	await expect(page.getByRole('alert')).toHaveText('Add a recipient.');
	await field(page, 'To').fill('ana@example.org, ben@');
	await page.getByRole('button', { name: 'Send' }).click();
	await expect(page.getByRole('alert')).toHaveText('To: "ben@" is not a mail address.');
	expect(mail.sends).toEqual([]);
	// The draft keeps the valid address only.
	await saved(page);
	expect([...mail.drafts.values()][0].to).toEqual([{ name: null, email: 'ana@example.org' }]);
});

test('a send limit keeps the draft, and a send with no known result can be checked again', async ({ page, context, baseURL }) => {
	const { mail } = await setup(page, context, baseURL!, { sendPlan: [429, 403, 502, '502-claimed', 'sending'] });
	await page.goto('/mail/compose');
	await field(page, 'To').fill('ana@example.org');
	await field(page, 'Message').fill('Text.');
	const send = page.getByRole('button', { name: 'Send', exact: true });
	await send.click();
	await expect(page.getByRole('alert')).toContainText('The send limit is 50 messages in 24 hours.');
	await expect(field(page, 'Message')).toBeEnabled();
	// A refused request did not reach the send step. The draft can change.
	await send.click();
	await expect(page.getByRole('alert')).toHaveText('The mail server returned an error.');
	await expect(field(page, 'Message')).toBeEnabled();
	// A server error with no send claim: the message was not sent. The draft can change.
	await send.click();
	await expect(page.getByRole('alert')).toContainText('The message was not sent.');
	await expect(field(page, 'Message')).toBeEnabled();
	await expect(send).toBeEnabled();
	// A server error with a send claim: the result is not known, so the draft cannot change.
	await send.click();
	await expect(page.getByRole('alert')).toContainText('The result of the send is not known.');
	await expect(field(page, 'Message')).toBeDisabled();
	await expect(field(page, 'To')).toBeDisabled();
	await expect(page.getByRole('button', { name: 'Discard' })).toBeDisabled();
	await expect(send).toHaveCount(0);
	// The control says what it does: it can send the message.
	const again = page.getByRole('button', { name: 'Check or send again' });
	await expect(again).toHaveAttribute('title', 'If the message did not leave, this sends it now.');
	await expect(page.getByText('If the message did not leave, "Check or send again" sends it now.')).toBeVisible();
	// The next answer says that another request has the send. The lock stays.
	await again.click();
	await expect(page.getByRole('alert')).toHaveCount(0);
	await expect(page.getByText('This message is in the send step.')).toBeVisible();
	await expect(field(page, 'Message')).toBeDisabled();
	expect(mail.sends).toHaveLength(5);
	const saves = mail.saves.length;
	// A reload keeps the lock, because the backend gives the send state. The text shows before a click.
	await page.reload();
	await expect(page.getByText('If the message did not leave, "Check or send again" sends it now.')).toBeVisible();
	await expect(field(page, 'Message')).toBeDisabled();
	// "Check or send again" sends no save. The mock now reports the result.
	[...mail.drafts.values()][0].send_state = 'sent';
	await page.getByRole('button', { name: 'Check or send again' }).click();
	await expect(page.getByRole('heading', { name: 'Sent' })).toBeVisible();
	expect(mail.saves.length).toBe(saves);
	expect(mail.sentMessages).toEqual([]);
});

// ---------------------------------------------------------------- acceptance check 4

test('delete moves to Trash, and a delete in Trash removes the message', async ({ page, context, baseURL }) => {
	const { mail } = await setup(page, context, baseURL!);
	await page.goto('/mail/t1?box=bIn');
	await expect(page.getByRole('heading', { name: 'Roof report' })).toBeVisible();
	await page.getByRole('button', { name: 'Delete', exact: true }).click();
	await expect(page).toHaveURL(/\/mail\?box=bIn$/);
	expect(mail.moves).toEqual([{ path: '/api/mail/threads/t1/move', body: { to: 'trash', from_mailbox: 'bIn' } }]);
	expect(mail.deletes).toEqual([]);

	// In Trash: no move. The person confirms, then each message is removed.
	await page.goto('/mail/tt?box=bTr');
	await expect(page.getByRole('heading', { name: 'Old' })).toBeVisible();
	await expect(page.getByRole('button', { name: 'Delete', exact: true })).toHaveCount(0);
	// A Trash message has no reply control.
	await expect(page.getByRole('button', { name: 'Reply' })).toHaveCount(0);
	const asked: string[] = [];
	page.once('dialog', (d) => {
		asked.push(d.message());
		void d.dismiss();
	});
	await page.getByRole('button', { name: 'Delete forever' }).click();
	expect(mail.deletes).toEqual([]);
	page.once('dialog', (d) => {
		asked.push(d.message());
		void d.accept();
	});
	await page.getByRole('button', { name: 'Delete forever' }).click();
	await expect(page).toHaveURL(/\/mail\?box=bTr$/);
	expect(asked).toEqual(['Delete these 2 messages forever?', 'Delete these 2 messages forever?']);
	expect(mail.deletes).toEqual(['/api/mail/messages/x1', '/api/mail/messages/x2']);
	expect(mail.moves).toHaveLength(1);
	await expectTouchTargets(page);
});

test('a message that is also in another folder is not removed from Trash', async ({ page, context, baseURL }) => {
	const { mail } = await setup(page, context, baseURL!);
	mail.threads.tt.messages[1] = message('x2', { thread_id: 'tt', mailbox_ids: ['bTr', 'bIn'], mailbox_roles: ['inbox', 'trash'] });
	await page.goto('/mail/tt?box=bTr');
	await expect(page.getByRole('article')).toHaveCount(2);
	// Only the message that is in Trash and in no other folder is removed.
	const asked: string[] = [];
	page.once('dialog', (d) => {
		asked.push(d.message());
		void d.accept();
	});
	await page.getByRole('button', { name: 'Delete forever' }).click();
	await expect(page).toHaveURL(/\/mail\?box=bTr$/);
	expect(asked).toEqual(['Delete this message forever?']);
	expect(mail.deletes).toEqual(['/api/mail/messages/x1']);
});

// ---------------------------------------------------------------- reply, reply all, forward

test('a reply names its source in the first save only', async ({ page, context, baseURL }) => {
	const { mail } = await setup(page, context, baseURL!);
	await page.goto('/mail/t1?box=bIn');
	const first = page.getByRole('article').nth(0);
	await first.getByRole('button', { name: 'Reply', exact: true }).click();
	await expect(page).toHaveURL(/\/mail\/compose\?box=bIn&thread=t1&msg=m1&mode=reply$/);
	await expect(page.getByRole('heading', { name: 'Reply' })).toBeVisible();
	await expect(field(page, 'To')).toHaveValue('Ana Agent <ana@example.org>');
	await expect(field(page, 'Subject')).toHaveValue('Re: Roof report');
	await expect(field(page, 'Message')).toHaveValue(/wrote:\n> Line one\.\n>\n>> older\n> Line two\.$/);
	// The view alone saves no draft.
	await page.waitForTimeout(1500);
	expect(mail.saves).toEqual([]);
	await field(page, 'Message').pressSequentially('Thanks.');
	await saved(page);
	expect(mail.saves[0].reply).toEqual({ account: 'own', email_id: 'm1' });
	expect(mail.saves[0].replace_id).toBeUndefined();
	expect(String(mail.saves[0].body).startsWith('Thanks.\n\nOn ')).toBe(true);
	// The browser sets no sender and no header.
	for (const key of Object.keys(mail.saves[0])) expect(['to', 'cc', 'bcc', 'subject', 'body', 'attachments', 'reply', 'replace_id']).toContain(key);
	await field(page, 'Message').pressSequentially(' More.');
	await expect.poll(() => mail.saves.length).toBe(2);
	expect(mail.saves[1].reply).toBeUndefined();
	expect(mail.saves[1].replace_id).toBe('d1');
	await saved(page);
	await expect(page).toHaveURL(/\/mail\/compose\?box=bIn&draft=d2$/);
	// "Back" goes to the folder of the thread.
	await page.getByRole('link', { name: 'Back' }).click();
	await expect(page).toHaveURL(/\/mail\?box=bIn$/);
});

test('reply all and forward fill the fields, and hostile text stays text', async ({ page, context, baseURL }) => {
	const { mail } = await setup(page, context, baseURL!);
	await page.goto('/mail/t1');
	await page.getByRole('article').nth(0).getByRole('button', { name: 'Reply all' }).click();
	await expect(field(page, 'To')).toHaveValue('Ana Agent <ana@example.org>, ben@example.net');
	await expect(field(page, 'Cc')).toHaveValue('"Doe, Cy" <cy@example.com>');
	await page.getByRole('link', { name: 'Back' }).click();

	await page.goto('/mail/t1');
	await page.getByRole('article').nth(1).getByRole('button', { name: 'Forward' }).click();
	await expect(page.getByRole('heading', { name: 'Forward' })).toBeVisible();
	await expect(field(page, 'To')).toHaveValue('');
	await expect(field(page, 'Subject')).toHaveValue(`Fwd: ${HOSTILE}`);
	await expect(field(page, 'Message')).toHaveValue(new RegExp('---------- Forwarded message ----------'));
	await expect(page.getByText('The attachments of the forwarded message are not included.')).toBeVisible();
	await field(page, 'To').fill('ben@example.net');
	await saved(page);
	// A forward starts a new thread. It names no reply source.
	expect(mail.saves[0].reply).toBeUndefined();
	await expectNoScriptRun(page);
	await expectTouchTargets(page);
	await noHorizontalScroll(page);
	expect(await cspViolations(page)).toEqual([]);
});

test('a reply to a message of the shared alerts mailbox names the alerts account', async ({ page, context, baseURL }) => {
	const { mail } = await setup(page, context, baseURL!);
	await page.goto('/mail/ta?a=alerts');
	await expect(page.getByRole('heading', { name: 'New listing alert' })).toBeVisible();
	await page.getByRole('button', { name: 'Reply', exact: true }).click();
	await expect(page).toHaveURL(/\/mail\/compose\?a=alerts&thread=ta&msg=ma&mode=reply$/);
	await expect(field(page, 'To')).toHaveValue('Portal <alerts@example.org>');
	// The sender is the own address. The alerts mailbox never sends.
	await expect(page.getByText(OWN)).toBeVisible();
	await field(page, 'Message').pressSequentially('Hi.');
	await saved(page);
	expect(mail.saves[0].reply).toEqual({ account: 'alerts', email_id: 'ma' });
});

test('a source message that does not exist shows a short text', async ({ page, context, baseURL }) => {
	const { mail } = await setup(page, context, baseURL!);
	await page.goto('/mail/compose?thread=t1&msg=nope&mode=reply');
	await expect(page.getByRole('alert')).toHaveText('The message does not exist in this account.');
	await page.goto('/mail/compose?draft=gone');
	await expect(page.getByRole('alert')).toContainText('This draft does not exist.');
	await expect(page.getByRole('link', { name: 'Open Drafts' })).toHaveAttribute('href', '/mail?box=bDr');
	expect(mail.saves).toEqual([]);
	await expectTouchTargets(page);
});

// ---------------------------------------------------------------- drafts

test('the Drafts folder opens a draft in the compose screen, and "Discard" removes it', async ({ page, context, baseURL }) => {
	const { mail } = await setup(page, context, baseURL!);
	mail.drafts.set('dA', { draft_id: 'dA', to: [{ name: null, email: 'ana@example.org' }], cc: [], bcc: [], subject: 'Kept draft', body_text: 'Text of the draft.', attachments: [], send_state: null });
	await page.goto('/mail?box=bDr');
	const row = page.getByRole('link', { name: /Kept draft/ });
	await expect(row).toHaveAttribute('href', '/mail/compose?box=bDr&draft=dA');
	await row.click();
	await expect(field(page, 'Subject')).toHaveValue('Kept draft');
	await expect(field(page, 'To')).toHaveValue('ana@example.org');
	// "Discard" asks first.
	page.once('dialog', (d) => void d.dismiss());
	await page.getByRole('button', { name: 'Discard' }).click();
	expect(mail.deletes).toEqual([]);
	page.once('dialog', (d) => void d.accept());
	await page.getByRole('button', { name: 'Discard' }).click();
	await expect(page).toHaveURL(/\/mail\?box=bDr$/);
	expect(mail.deletes).toEqual(['/api/mail/drafts/dA']);
	await expect(page.getByText('No mail here.')).toBeVisible();
});

test('a failed save shows the error, and the next change saves again', async ({ page, context, baseURL }) => {
	const { mail } = await setup(page, context, baseURL!, { failSave: 503 });
	await page.goto('/mail/compose');
	await field(page, 'Subject').fill('Hello');
	await expect(page.getByRole('alert')).toHaveText('The draft is not saved. The mail server is not available.');
	await expect(status(page)).toHaveText('Not saved');
	mail.failSave = null;
	await field(page, 'Subject').fill('Hello again');
	await saved(page);
	await expect(page.getByRole('alert')).toHaveCount(0);
	expect([...mail.drafts.values()][0].subject).toBe('Hello again');
});

test('a failed save runs again after a wait time with no action of the person', async ({ page, context, baseURL }) => {
	const { mail } = await setup(page, context, baseURL!, { failSave: 503 });
	await page.goto('/mail/compose');
	await field(page, 'Subject').fill('Hello');
	await expect(status(page)).toHaveText('Not saved');
	const tries = mail.saves.length;
	mail.failSave = null;
	// The first wait time is 5 seconds.
	await expect(status(page)).toHaveText('Saved', { timeout: 9000 });
	expect(mail.saves.length).toBe(tries + 1);
	await expect(page.getByRole('alert')).toHaveCount(0);
	expect([...mail.drafts.values()][0].subject).toBe('Hello');
	// A refused value does not run again.
	mail.failSave = 422;
	await field(page, 'Subject').fill('Hello 2');
	await expect(status(page)).toHaveText('Not saved');
	const refused = mail.saves.length;
	await page.waitForTimeout(6000);
	expect(mail.saves.length).toBe(refused);
});

test('"Back" waits for the save, and a failed save keeps the screen', async ({ page, context, baseURL }) => {
	const { mail } = await setup(page, context, baseURL!, { saveDelay: 300 });
	await page.goto('/mail/compose?box=bIn');
	// A move immediately after a change: the draft is saved before the screen goes away.
	await field(page, 'Subject').fill('Fast');
	await page.getByRole('link', { name: 'Back' }).click();
	await expect(page).toHaveURL(/\/mail\?box=bIn$/);
	expect([...mail.drafts.values()].map((d) => d.subject)).toEqual(['Fast']);

	// A failed save: the screen asks. With "Cancel", the screen stays and shows the error.
	const id = [...mail.drafts.keys()][0];
	await page.goto(`/mail/compose?box=bIn&draft=${id}`);
	await expect(field(page, 'Subject')).toHaveValue('Fast');
	mail.failSave = 503;
	await field(page, 'Message').fill('Text that must not get lost.');
	const asked: string[] = [];
	page.once('dialog', (d) => {
		asked.push(d.message());
		void d.dismiss();
	});
	await page.getByRole('link', { name: 'Back' }).click();
	await expect(page.getByRole('alert')).toHaveText('The draft is not saved. The mail server is not available.');
	expect(asked).toEqual(['The draft is not saved. Leave and lose the changes?']);
	await expect(page).toHaveURL(/\/mail\/compose\?/);
	await expect(field(page, 'Message')).toHaveValue('Text that must not get lost.');
	// The mail server is back. "Back" saves and then moves.
	mail.failSave = null;
	await page.getByRole('link', { name: 'Back' }).click();
	await expect(page).toHaveURL(/\/mail\?box=bIn$/);
	expect([...mail.drafts.values()].map((d) => d.body_text)).toEqual(['Text that must not get lost.']);
});

test('a draft that another window removed is saved as a new draft with no click', async ({ page, context, baseURL }) => {
	const { mail } = await setup(page, context, baseURL!);
	await page.goto('/mail/compose');
	await field(page, 'Subject').fill('Hello');
	await saved(page);
	mail.drafts.clear();
	await field(page, 'Message').fill('The text stays on the screen.');
	await expect(page.getByText('Saved as a new draft')).toBeVisible();
	await saved(page);
	await expect(page.getByRole('button', { name: 'Save as new draft' })).toHaveCount(0);
	const n = mail.saves.length;
	expect(mail.saves[n - 2].replace_id).toBeDefined();
	expect(mail.saves[n - 1].replace_id).toBeUndefined();
	expect([...mail.drafts.values()].map((d) => d.body_text)).toEqual(['The text stays on the screen.']);
	// The next change replaces the new draft.
	await field(page, 'Message').fill('More text.');
	await expect.poll(() => [...mail.drafts.values()].map((d) => d.body_text)).toEqual(['More text.']);
	expect(mail.saves[mail.saves.length - 1].replace_id).toBeDefined();
});

test('when the save as a new draft also fails, the screen keeps the text and asks before the page closes', async ({ page, context, baseURL }) => {
	const { mail } = await setup(page, context, baseURL!);
	await page.goto('/mail/compose');
	await field(page, 'Subject').fill('Hello');
	await saved(page);
	mail.drafts.clear();
	mail.failFresh = 503;
	await field(page, 'Message').fill('The text stays on the screen.');
	await expect(page.getByText('The saved draft is gone.')).toBeVisible();
	await expect(status(page)).toHaveText('Not saved');
	// The browser asks before the page closes, because only the screen has the text.
	const prompt = () =>
		page.evaluate(() => {
			const e = new Event('beforeunload', { cancelable: true });
			window.dispatchEvent(e);
			return e.defaultPrevented;
		});
	expect(await prompt()).toBe(true);
	// No more automatic save runs in this state.
	const n = mail.saves.length;
	await field(page, 'Message').pressSequentially(' More.');
	await page.waitForTimeout(1500);
	expect(mail.saves.length).toBe(n);
	mail.failFresh = null;
	await page.getByRole('button', { name: 'Save as new draft' }).click();
	await saved(page);
	expect(mail.saves[mail.saves.length - 1].replace_id).toBeUndefined();
	expect([...mail.drafts.values()][0].body_text).toBe('The text stays on the screen. More.');
	expect(await prompt()).toBe(false);
});

test('"Send" does not send a copy of a removed draft without a second click', async ({ page, context, baseURL }) => {
	const { mail } = await setup(page, context, baseURL!);
	await page.goto('/mail/compose');
	await field(page, 'To').fill('ana@example.org');
	await field(page, 'Subject').fill('Hello');
	await saved(page);
	// Another window sent or deleted the draft.
	mail.drafts.clear();
	const send = page.getByRole('button', { name: 'Send', exact: true });
	await send.click();
	await expect(page.getByRole('alert')).toContainText('The saved draft was gone.');
	expect(mail.sends).toEqual([]);
	expect(mail.drafts.size).toBe(1);
	await send.click();
	await expect(page.getByRole('heading', { name: 'Sent' })).toBeVisible();
	expect(mail.sentMessages).toHaveLength(1);
});

test('a draft with an attachment can be opened again, changed two times and sent', async ({ page, context, baseURL }) => {
	const { mail } = await setup(page, context, baseURL!);
	await page.goto('/mail/compose');
	await field(page, 'To').fill('ana@example.org');
	const bytes = randomBytes(4000);
	const sha = createHash('sha256').update(bytes).digest('hex');
	await page.getByTestId('files').setInputFiles({ name: 'plan.pdf', mimeType: 'application/pdf', buffer: bytes });
	await saved(page);
	await expect.poll(() => mail.drafts.size).toBe(1);
	// The upload blob is gone. Each later save must name the stored part of the newest draft.
	expect(mail.uploadBlobs.size).toBe(0);
	await field(page, 'Subject').fill('One');
	await expect.poll(() => [...mail.drafts.values()].map((d) => d.subject)).toEqual(['One']);
	await saved(page);

	await page.reload();
	await expect(page.getByRole('region', { name: 'Attachments' }).getByRole('listitem')).toContainText('plan.pdf');
	await field(page, 'Message').fill('Change 1.');
	await expect.poll(() => [...mail.drafts.values()].map((d) => d.body_text)).toEqual(['Change 1.']);
	await saved(page);
	await field(page, 'Message').fill('Change 2.');
	await expect.poll(() => [...mail.drafts.values()].map((d) => d.body_text)).toEqual(['Change 2.']);
	await saved(page);
	await expect(page.getByRole('alert')).toHaveCount(0);
	// A second file during the same session. The first file keeps its place.
	await page.getByTestId('files').setInputFiles({ name: 'notes.txt', mimeType: 'text/plain', buffer: Buffer.from('notes') });
	await expect.poll(() => [...mail.drafts.values()][0].attachments.map((a) => a.name)).toEqual(['plan.pdf', 'notes.txt']);
	await saved(page);

	await page.getByRole('button', { name: 'Send', exact: true }).click();
	await expect(page.getByRole('heading', { name: 'Sent' })).toBeVisible();
	const sentDraft = mail.drafts.get(mail.sentMessages[0])!;
	expect(sentDraft.attachments.map((a) => a.name)).toEqual(['plan.pdf', 'notes.txt']);
	expect(mail.blobs.get(sentDraft.attachments[0].blob_id)!.sha).toBe(sha);
	// Only the blobs of the sent message exist. No save named a blob that was gone.
	expect([...mail.blobs.keys()].sort()).toEqual(sentDraft.attachments.map((a) => a.blob_id).sort());
});
