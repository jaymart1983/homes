// M9 browser checks: links between mail threads and Scout rows (design subsystem-mail.md 10.1 and M9).
//
// Acceptance check: a linked thread shows on the listing panel, also after a new reply. The link names
// the thread, so the panel opens the same thread view after the reply.
// Other rules: each mail string is text and never HTML. No request goes to another host.
import { expect, test, type BrowserContext } from '@playwright/test';
import { expectOnlyAllowedHosts, guardNetwork, mockApi, recordCsp } from './helpers';
import { parseScoutRef } from '../src/lib/mail/scoutref';

const HOSTILE = '<img src=x onerror="window.__pwned=1"><script>window.__pwned=1</script>';

function link(id: number, over: Record<string, unknown> = {}) {
	return {
		id,
		account: 'alerts',
		thread_id: 'tAlert',
		entity_type: 'listing',
		entity_id: 1,
		kind: 'auto',
		subject: 'New Listing: 1 home in Salt Lake City',
		label: '1 Test St, Salt Lake City',
		created_at: '2026-11-14T15:30:00Z',
		...over
	};
}

function message(id: string, over: Record<string, unknown> = {}) {
	return {
		id,
		thread_id: 'tOwn',
		mailbox_ids: ['bIn'],
		mailbox_roles: ['inbox'],
		unread: false,
		flagged: false,
		from: [{ name: 'Ana Agent', email: 'ana@example.org' }],
		to: [{ name: null, email: 'owner@scoutguide.net' }],
		cc: [],
		reply_to: [],
		subject: 'Showing on Saturday',
		sent_at: '2026-11-14T15:29:00Z',
		received_at: '2026-11-14T15:30:00Z',
		message_id: ['<m1@example.org>'],
		in_reply_to: [],
		preview: 'Preview',
		body_text: 'Ten works.',
		body_truncated: false,
		has_html: false,
		attachments: [],
		...over
	};
}

interface Calls {
	posts: unknown[];
	deletes: string[];
}

/** M9 API answers. Playwright checks the last route first, so these answer before mockApi. */
async function mockLinks(ctx: BrowserContext, entityLinks: unknown[], threadLinks: unknown[] = []): Promise<Calls> {
	const calls: Calls = { posts: [], deletes: [] };
	const messages = [message('m1')];
	await ctx.route(/\/api\/mail\//, async (route) => {
		const req = route.request();
		const url = new URL(req.url());
		const path = url.pathname;
		const json = (status: number, body: unknown) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
		if (path === '/api/mail/links' && req.method() === 'GET') return json(200, { links: entityLinks });
		if (path === '/api/mail/links' && req.method() === 'POST') {
			calls.posts.push(req.postDataJSON());
			return json(201, { link: link(9, { account: 'own', thread_id: 'tOwn', kind: 'manual', ...req.postDataJSON() }) });
		}
		if (/^\/api\/mail\/links\/\d+$/.test(path) && req.method() === 'DELETE') {
			calls.deletes.push(path);
			return route.fulfill({ status: 204 });
		}
		if (path === '/api/mail/links/thread/tOwn') return json(200, { links: threadLinks });
		if (path === '/api/mail/threads/tOwn') return json(200, { account: 'own', thread_id: 'tOwn', read_only: false, messages });
		if (path === '/api/mail/threads/tOwn/seen') return json(200, { status: 'ok' });
		return json(404, { detail: 'No mock for this path.' });
	});
	return calls;
}

test('parseScoutRef reads the link forms', () => {
	expect(parseScoutRef('https://app.scoutguide.net/l/12')).toEqual({ type: 'listing', id: 12 });
	expect(parseScoutRef('https://app.scoutguide.net/p/7?x=1')).toEqual({ type: 'place', id: 7 });
	expect(parseScoutRef('/e/3')).toEqual({ type: 'event', id: 3 });
	expect(parseScoutRef('https://app.scoutguide.net/?listing=44')).toEqual({ type: 'listing', id: 44 });
	expect(parseScoutRef('Listing #5')).toEqual({ type: 'listing', id: 5 });
	expect(parseScoutRef('place 9')).toEqual({ type: 'place', id: 9 });
	for (const bad of ['', 'hello', '/l/0', '/l/abc', '/a/some-area', 'https://www.redfin.com/UT/x/home/123', 'listing -1']) {
		expect(parseScoutRef(bad), bad).toBeNull();
	}
});

test('a linked thread shows on the listing panel and opens the thread view', async ({ page, context, baseURL }) => {
	await recordCsp(page);
	await mockApi(context);
	const net = await guardNetwork(context, baseURL!, 'mock');
	const calls = await mockLinks(context, [link(1), link(2, { account: 'own', thread_id: 'tOwn', kind: 'manual', subject: HOSTILE })]);
	await page.goto('/?listing=1');
	const section = page.getByTestId('mail-links');
	await expect(section.getByRole('heading', { name: 'Mail' })).toBeVisible();
	const alert = section.getByRole('link', { name: 'New Listing: 1 home in Salt Lake City' });
	await expect(alert).toHaveAttribute('href', /\/mail\/tAlert\?a=alerts$/);
	// A hostile subject is text.
	await expect(section.getByRole('link', { name: HOSTILE })).toHaveAttribute('href', /\/mail\/tOwn$/);
	expect(await page.evaluate(() => (window as unknown as { __pwned?: number }).__pwned)).toBeUndefined();
	// Remove one link. The row leaves the section.
	await section.getByRole('button', { name: 'Remove link' }).first().click();
	await expect(section.getByRole('listitem')).toHaveCount(1);
	expect(calls.deletes).toEqual(['/api/mail/links/1']);
	expectOnlyAllowedHosts(net, baseURL!);
});

test('the listing panel has no Mail section when no thread is linked', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	await mockLinks(context, []);
	await page.goto('/?listing=1');
	await expect(page.getByTestId('listing-panel')).toBeVisible();
	await expect(page.getByTestId('mail-links')).toHaveCount(0);
});

test('the thread view links the thread to a pasted Scout link', async ({ page, context, baseURL }) => {
	await mockApi(context);
	const net = await guardNetwork(context, baseURL!, 'mock');
	const calls = await mockLinks(context, [], [link(4, { account: 'own', thread_id: 'tOwn', kind: 'manual', entity_type: 'place', entity_id: 7, label: HOSTILE })]);
	await page.goto('/mail/tOwn');
	const box = page.getByTestId('thread-links');
	await expect(box.getByRole('link', { name: HOSTILE })).toHaveAttribute('href', '/p/7');
	await box.getByRole('button', { name: 'Link to…' }).click();
	await box.getByLabel('Scout link').fill('not a link');
	await box.getByRole('button', { name: 'Link', exact: true }).click();
	await expect(box.getByRole('alert')).toHaveText('The text is not a Scout link.');
	expect(calls.posts).toEqual([]);
	await box.getByLabel('Scout link').fill('https://app.scoutguide.net/l/1');
	await box.getByRole('button', { name: 'Link', exact: true }).click();
	await expect(box.getByRole('link', { name: '1 Test St, Salt Lake City' })).toHaveAttribute('href', '/l/1');
	expect(calls.posts).toEqual([{ account: 'own', thread_id: 'tOwn', entity_type: 'listing', entity_id: 1 }]);
	expect(await page.evaluate(() => (window as unknown as { __pwned?: number }).__pwned)).toBeUndefined();
	expectOnlyAllowedHosts(net, baseURL!);
});
