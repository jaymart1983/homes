// AIR-PLAN S4: the Files drawer. Tiles, open and back, autosave of the title, the text and the note,
// the 409 notice, flag for review with the badge of the other person, comments and the ?file= deep link.
// The tests answer /api/files, /api/users and /api/notifications with an in-memory mock.
import { expect, test, type BrowserContext, type Locator, type Page, type Route } from '@playwright/test';
import { guardNetwork, mapCenter, mapPadding, mockApi, rendered, samplePadding, USER, waitForMap } from './helpers';

/** True in the phone project. Below 800 px the File is one panel at a time, and its parts are tabs (FileView.svelte). */
const isPhone = () => test.info().project.name === 'phone-375';
const DESKTOP_ONLY = 'Desktop layout. On a phone the File parts are tabs, and a listing replaces the File.';

const PARTNER = { id: 2, username: 'partner', display_name: 'Partner', role: 'member', totp_enrolled: true };

interface MockFile {
	id: number;
	title: string;
	kind: string;
	body_md: string;
	version: number;
	status: string;
	review: { id: number; state: string; reviewer_user_id: number; requested_by: number; note: string | null } | null;
	comments: { id: number; review_id: number | null; author_user_id: number; body: string; created_at: string }[];
	notes: { author_user_id: number; body: string; updated_at: string }[];
	/** The visit field of the other agent (contract: visited_at on each File, PATCH {"visited": bool}). Absent: no field. */
	visited_at?: string | null;
	/** The executive summary (owner, 2026-11-18). */
	summary_md?: string;
	/** A research run finished after the last open of the viewer. The GET of the File clears it. */
	researchNew?: boolean;
}

/** Shared state of the mock server for both persons. */
class FilesServer {
	files: MockFile[] = [
		{ id: 1, title: 'Boise house', kind: 'house', body_md: 'Big **yard**.', version: 1, status: 'active', review: null, comments: [], notes: [] },
		{ id: 2, title: 'North End', kind: 'neighborhood', body_md: 'Walkable.', version: 3, status: 'active', review: null, comments: [], notes: [] }
	];
	patches: { id: number; body: Record<string, unknown> }[] = [];
	notePuts: { id: number; body: string }[] = [];
	notifications: { user: number; item: Record<string, unknown> }[] = [];
	/** The Notes blocks of each File (round 4). */
	blocks: { id: number; file_id: number; author_user_id: number; actor: string; seq: number; body: string; updated_at: string }[] = [
		{ id: 1, file_id: 1, author_user_id: 2, actor: 'user', seq: 0, body: 'Partner likes the yard.', updated_at: '2026-11-17T09:00:00Z' }
	];
	/** The next PATCH answers 409 with this server state. */
	conflictNext: { title: string; body_md: string; by: string } | null = null;

	tile(f: MockFile) {
		return {
			id: f.id,
			title: f.title,
			kind: f.kind,
			listing_id: null,
			saved_area_id: null,
			excerpt: f.body_md.replace(/[*#]/g, ''),
			created_by: 'user:1',
			updated_by: 'user:1',
			status: f.status,
			version: f.version,
			updated_at: '2026-11-17T10:00:00Z',
			review: f.review ? { id: f.review.id, state: f.review.state, reviewer_user_id: f.review.reviewer_user_id, requested_by: f.review.requested_by } : null,
			unread: f.id === 2,
			listing_ids: this.refs(f).map((r) => r.id),
			...('visited_at' in f ? { visited_at: f.visited_at } : {}),
			summary_md: f.summary_md ?? '',
			research_new: f.researchNew === true
		};
	}

	refs(f: MockFile) {
		return [...f.body_md.matchAll(/\[\[listing:(\d+)\]\]/g)].map((m) => ({ type: 'listing', id: Number(m[1]), label: m[1] === '1' ? '123 Main St' : `${m[1]} Test St` }));
	}

	doc(f: MockFile) {
		return { ...this.tile(f), body_md: f.body_md, updated_by_name: 'Owner' };
	}

	async install(ctx: BrowserContext, viewer: number) {
		await ctx.route(/\/api\/(files|users|notifications)/, (route: Route) => this.handle(route, viewer));
	}

	private async handle(route: Route, viewer: number) {
		const req = route.request();
		const url = new URL(req.url());
		const path = url.pathname;
		const method = req.method();
		const json = (status: number, body: unknown) =>
			route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
		const body = req.postData() ? JSON.parse(req.postData()!) : {};
		if (path === '/api/users') return json(200, { users: [{ id: 1, display_name: 'Owner' }, { id: 2, display_name: 'Partner' }] });
		if (path === '/api/notifications') {
			const items = this.notifications.filter((n) => n.user === viewer).map((n) => n.item);
			return json(200, { items, unread_count: items.filter((i) => !i.read_at).length });
		}
		if (path === '/api/notifications/read') return json(200, { unread_count: 0 });
		if (path === '/api/files' && method === 'GET') {
			const q = (url.searchParams.get('q') ?? '').toLowerCase();
			return json(200, { files: this.files.filter((f) => f.title.toLowerCase().includes(q)).map((f) => this.tile(f)) });
		}
		if (path === '/api/files' && method === 'POST') {
			const f: MockFile = { id: this.files.length + 1, title: body.title, kind: body.kind, body_md: '', version: 1, status: 'active', review: null, comments: [], notes: [] };
			this.files.push(f);
			return json(201, { file: this.doc(f) });
		}
		const m = /^\/api\/files\/(\d+)(\/.*)?$/.exec(path);
		const f = m ? this.files.find((x) => x.id === Number(m[1])) : undefined;
		if (!m || !f) return json(404, { detail: 'The File does not exist.' });
		const rest = m[2] ?? '';
		if (rest === '' && method === 'GET') f.researchNew = false;
		if (rest === '' && method === 'GET')
			return json(200, {
				file: this.doc(f),
				notes: f.notes,
				note_blocks: this.blocks.filter((b) => b.file_id === f.id),
				review: f.review,
				comments: f.comments,
				refs: this.refs(f)
			});
		if (rest === '/live') return json(200, { version: f.version, title: f.title, body_md: f.body_md, refs: this.refs(f), run: null });
		if (rest === '' && method === 'PATCH' && 'visited' in body) {
			this.patches.push({ id: f.id, body });
			f.visited_at = body.visited ? '2026-11-18T10:00:00Z' : null;
			return json(200, { visited_at: f.visited_at });
		}
		if (rest === '' && method === 'PATCH') {
			this.patches.push({ id: f.id, body });
			if (this.conflictNext) {
				f.version += 1;
				f.title = this.conflictNext.title;
				f.body_md = this.conflictNext.body_md;
				const by = this.conflictNext.by;
				this.conflictNext = null;
				return json(409, { version: f.version, title: f.title, body_md: f.body_md, updated_by_name: by });
			}
			if (body.version !== f.version) return json(409, { version: f.version, title: f.title, body_md: f.body_md, updated_by_name: 'Partner' });
			if (typeof body.title === 'string') f.title = body.title;
			if (typeof body.body_md === 'string') f.body_md = body.body_md;
			f.version += 1;
			return json(200, { version: f.version, updated_at: '2026-11-17T11:00:00Z' });
		}
		if (rest === '/notes/mine') {
			this.notePuts.push({ id: f.id, body: body.body });
			return json(200, { updated_at: '2026-11-17T11:00:00Z' });
		}
		if (rest === '/notes/blocks' && method === 'POST') {
			const b = { id: this.blocks.length + 1, file_id: f.id, author_user_id: viewer, actor: 'user', seq: this.blocks.length, body: body.body, updated_at: '2026-11-17T11:00:00Z' };
			this.blocks.push(b);
			this.notePuts.push({ id: f.id, body: body.body });
			return json(201, { block: b });
		}
		const bm = /^\/notes\/blocks\/(\d+)$/.exec(rest);
		if (bm && method === 'PUT') {
			const b = this.blocks.find((x) => x.id === Number(bm[1]));
			if (!b) return json(404, { detail: 'No block.' });
			if (b.author_user_id !== viewer) return json(403, { detail: 'Not yours.' });
			b.body = body.body;
			this.notePuts.push({ id: f.id, body: body.body });
			return json(200, { block: b });
		}
		if (rest === '/review') {
			f.review = { id: 9, state: 'open', reviewer_user_id: body.reviewer_user_id, requested_by: viewer, note: body.note };
			this.notifications.push({
				user: body.reviewer_user_id,
				item: { id: 50, kind: 'file.review_requested', title: `Review: ${f.title}`, body: '', link: `/?file=${f.id}`, created_at: '2026-11-17T11:00:00Z', read_at: null }
			});
			return json(201, { review: { ...f.review, created_at: '2026-11-17T11:00:00Z', done_at: null } });
		}
		if (rest === '/comments') {
			const c = { id: f.comments.length + 1, review_id: null, author_user_id: viewer, body: body.body, created_at: '2026-11-17T11:00:00Z' };
			f.comments.push(c);
			return json(201, { comment: c });
		}
		return json(404, { detail: 'No mock for this path.' });
	}
}

async function openMap(page: Page, ctx: BrowserContext, baseURL: string, server: FilesServer, viewer = USER.id, path = '/') {
	await mockApi(ctx);
	if (viewer !== USER.id) await ctx.route('**/api/auth/me', (r) => r.fulfill({ contentType: 'application/json', body: JSON.stringify(PARTNER) }));
	await server.install(ctx, viewer);
	await guardNetwork(ctx, baseURL, 'mock');
	await page.goto(path);
	// The tile stack sits at the right edge of the map (a strip at the bottom on a phone).
	await expect(page.getByTestId('file-stack')).toBeVisible();
}

test('the tiles peek from the right edge, a tile opens the floating File window, AiF is a bubble, and Close returns', async ({ page, context, baseURL }) => {
	test.skip(isPhone(), DESKTOP_ONLY);
	const server = new FilesServer();
	await openMap(page, context, baseURL!, server);
	const tiles = page.getByTestId('file-tile');
	await expect(tiles).toHaveCount(2);
	await expect(tiles.first()).toContainText('Boise house');
	await expect(tiles.first()).toContainText('House');
	// Only the left part of each tile shows. The tiles overlap from top to bottom.
	const width = page.viewportSize()!.width;
	const t0 = (await tiles.nth(0).boundingBox())!;
	const t1 = (await tiles.nth(1).boundingBox())!;
	expect(t0.x).toBeGreaterThan(width - 100);
	expect(t1.y).toBeGreaterThan(t0.y);
	expect(t1.y).toBeLessThan(t0.y + t0.height);
	await tiles.first().click();
	const view = page.getByTestId('file-view');
	await expect(view).toBeVisible();
	await expect(view).toHaveAttribute('data-mode', 'panel');
	await expect(page.getByTestId('file-title')).toHaveValue('Boise house');
	await expect(view.getByTestId('rich').first()).toContainText('Big yard.');
	await expect(tiles.first()).toHaveAttribute('aria-current', 'true');
	// The window slides in next to the tiles. It is about half the window wide and floats (not full height).
	await page.mouse.move(10, 400);
	await expect
		.poll(async () => {
			const fb = (await view.boundingBox())!;
			const tb = (await tiles.nth(1).boundingBox())!;
			return fb.x + fb.width <= tb.x + 1;
		})
		.toBe(true);
	const fileBox = (await view.boundingBox())!;
	expect(fileBox.width).toBeGreaterThan(width * 0.4);
	expect(fileBox.width).toBeLessThan(width * 0.6);
	expect(fileBox.y).toBeGreaterThan(40);
	// AiF is a mascot bubble in the lower left corner of the window. A click opens its chat there.
	const bubble = page.getByTestId('aif-bubble');
	const bb = (await bubble.boundingBox())!;
	expect(bb.x).toBeLessThan(fileBox.x + 40);
	expect(bb.y + bb.height).toBeGreaterThan(fileBox.y + fileBox.height - 40);
	const aif = page.getByTestId('file-aif');
	await expect(aif).toBeHidden();
	await bubble.click();
	await expect(aif).toBeVisible();
	await expect(aif.getByTestId('air-thread')).toHaveAttribute('data-file-id', '1');
	// No Comments. Delete and Archive are in the menus only.
	await expect(view.getByText('Comments')).toHaveCount(0);
	await expect(view.getByRole('menuitem', { name: 'Delete' })).toHaveCount(0);
	await expect(page.getByTestId('file-tile-menu')).toHaveCount(2);
	await page.getByTestId('file-back').click();
	await expect(view).toHaveCount(0);
	await expect(tiles).toHaveCount(2);
});

test('a hover pulls a tile out, its addresses show a photo card, and a click opens the listing at the map center', async ({ page, context, baseURL }) => {
	test.skip(isPhone(), 'A phone has no hover. The strip opens the File.');
	const server = new FilesServer();
	server.files[0].body_md = 'Picks: [[listing:1]] and [[listing:3]].';
	const cards = [1, 3].map((id) => ({ id, address: id === 1 ? '123 Main St' : '3 Test St', city: 'Lehi', price: 500000, beds: 3, baths: 2, sqft: 1800, status: 'active', lat: 40.7, lon: -111.8, thumb: null }));
	await openMap(page, context, baseURL!, server);
	await context.route('**/api/listings/cards?*', (r) => r.fulfill({ contentType: 'application/json', body: JSON.stringify({ cards }) }));
	await waitForMap(page);
	const tile = page.getByTestId('file-tile').first();
	const before = (await tile.boundingBox())!;
	await tile.hover({ position: { x: 20, y: 20 } });
	// The tile slides out to the left with an eased move.
	await expect.poll(async () => (await tile.boundingBox())!.x).toBeLessThan(before.x - 150);
	const addr = page.getByTestId('tile-address');
	await expect(addr).toHaveText(['123 Main St', '3 Test St']);
	// An address works only after the pointer moved over it after the slide (owner bug: a click-through).
	await expect(async () => {
		await addr.first().hover({ position: { x: 6, y: 4 } });
		await addr.first().hover();
		await expect(page.getByTestId('address-card')).toBeVisible({ timeout: 500 });
	}).toPass();
	await expect(page.getByTestId('address-card')).toContainText('123 Main St');
	await addr.first().click();
	await expect(page.getByTestId('listing-panel')).toBeVisible();
	// The map centers listing 1 in the free part of the map.
	await expect
		.poll(async () => {
			const c = await mapCenter(page);
			return Math.abs(c[0] + 111.88) < 1e-4 && Math.abs(c[1] - 40.76) < 1e-4;
		})
		.toBe(true);
});

test('the map keeps its center point while the File window opens and closes', async ({ page, context, baseURL }) => {
	test.skip(isPhone(), DESKTOP_ONLY);
	const server = new FilesServer();
	await openMap(page, context, baseURL!, server);
	await waitForMap(page);
	const start = (await mapPadding(page))!;
	const before = await mapCenter(page);
	const seen = samplePadding(page, 'right', 1100);
	await page.getByTestId('file-tile').first().click();
	const rights = await seen;
	await expect.poll(async () => (await mapPadding(page))!.right).toBeGreaterThan(start.right + 300);
	const open = (await mapPadding(page))!.right;
	// No jump: the padding passes through values between the start and the end.
	expect(rights.some((v) => v > start.right + 20 && v < open - 20)).toBe(true);
	const mid = await mapCenter(page);
	expect(Math.abs(mid[0] - before[0])).toBeLessThan(1e-6);
	expect(Math.abs(mid[1] - before[1])).toBeLessThan(1e-6);
	await page.getByTestId('file-back').click();
	await expect.poll(async () => (await mapPadding(page))!.right).toBe(start.right);
	const after = await mapCenter(page);
	expect(Math.abs(after[0] - before[0])).toBeLessThan(1e-6);
	expect(Math.abs(after[1] - before[1])).toBeLessThan(1e-6);
});

test('a File shows the visit mark, the toggle sends {"visited": true}, and the filter shows visited Files', async ({ page, context, baseURL }) => {
	const server = new FilesServer();
	server.files[0].visited_at = null;
	server.files[1].visited_at = '2026-11-10T10:00:00Z';
	await openMap(page, context, baseURL!, server);
	await expect(page.getByTestId('tile-visited')).toHaveCount(1);
	await page.getByTestId('file-tile').first().click();
	const toggle = page.getByTestId('file-visited');
	await expect(toggle).toHaveAttribute('aria-pressed', 'false');
	await toggle.click();
	await expect(toggle).toHaveAttribute('aria-pressed', 'true');
	await expect.poll(() => server.patches.at(-1)).toEqual({ id: 1, body: { visited: true } });
	await expect(page.getByTestId('tile-visited')).toHaveCount(2);
	await page.getByTestId('file-back').click();
	// The Files part of the Filter panel: "Not visited" shows no tile now. "All" shows both.
	await page.getByTestId('filter-button').click();
	await page.getByRole('radio', { name: 'Not visited', exact: true }).click();
	await expect(page.getByTestId('file-tile')).toHaveCount(0);
	await page.getByRole('radio', { name: 'All', exact: true }).click();
	await expect(page.getByTestId('file-tile')).toHaveCount(2);
});

test('a File with no visit field shows no visit mark', async ({ page, context, baseURL }) => {
	const server = new FilesServer();
	await openMap(page, context, baseURL!, server);
	await expect(page.getByTestId('file-tile')).toHaveCount(2);
	await page.getByTestId('file-tile').first().click();
	await expect(page.getByTestId('file-title')).toHaveValue('Boise house');
	await expect(page.getByTestId('file-visited')).toHaveCount(0);
});

test('the master search finds a File by its title and opens it', async ({ page, context, baseURL }) => {
	const server = new FilesServer();
	await openMap(page, context, baseURL!, server);
	await expect(page.getByTestId('file-tile')).toHaveCount(2);
	await page.getByRole('combobox', { name: 'Search the map and Files' }).fill('north');
	await page.getByTestId('search-results').getByRole('button', { name: /North End/ }).click();
	await expect(page.getByTestId('file-title')).toHaveValue('North End');
});

test('the title, the text and my note save automatically', async ({ page, context, baseURL }) => {
	const server = new FilesServer();
	await openMap(page, context, baseURL!, server);
	await page.getByTestId('file-tile').first().click();
	const title = page.getByTestId('file-title');
	await expect(title).toHaveValue('Boise house');
	await title.fill('Boise house, east');
	await expect(page.getByTestId('save-state')).toHaveText('Saving…');
	await expect.poll(() => server.patches.length).toBe(1);
	expect(server.patches[0]).toEqual({ id: 1, body: { version: 1, title: 'Boise house, east', body_md: 'Big **yard**.' } });
	await expect(page.getByTestId('save-state')).toHaveText('Saved');
	await page.getByTestId('file-edit-toggle').click();
	await page.getByTestId('file-body').fill('Big yard. New roof.');
	await expect.poll(() => server.patches.length).toBe(2);
	expect(server.patches[1].body).toEqual({ version: 2, title: 'Boise house, east', body_md: 'Big yard. New roof.' });
	// The Notes: the block of the partner is read only, with initials. A new note is a new block of mine.
	await expect(page.getByTestId('note-block').first()).toContainText('Partner likes the yard.');
	await expect(page.getByTestId('note-block').first()).toContainText('P');
	await page.getByTestId('my-note').fill('I like it');
	await expect.poll(() => server.notePuts).toEqual([{ id: 1, body: 'I like it' }]);
	await expect(page.getByTestId('my-note-block')).toHaveValue('I like it');
	await page.getByTestId('my-note-block').fill('I like it a lot');
	await expect.poll(() => server.notePuts.length).toBe(2);
	expect(server.blocks.find((b) => b.id === 2)!.body).toBe('I like it a lot');
	await expect(page.getByTestId('save-state')).toHaveText('Saved');
});

test('a change of the other person shows "Updated by" and loads the server text', async ({ page, context, baseURL }) => {
	const server = new FilesServer();
	await openMap(page, context, baseURL!, server);
	await page.getByTestId('file-tile').first().click();
	server.conflictNext = { title: 'Boise house', body_md: 'Partner text', by: 'Partner' };
	await page.getByTestId('file-title').fill('Mine');
	await expect(page.getByTestId('file-notice')).toHaveText('Updated by Partner');
	await expect(page.getByTestId('file-title')).toHaveValue('Boise house');
	await expect(page.getByTestId('file-view').getByTestId('rich').first()).toContainText('Partner text');
});

test('"!" flags the File for review and the other person gets the badge', async ({ browser, page, context, baseURL }) => {
	const server = new FilesServer();
	await openMap(page, context, baseURL!, server);
	await page.getByTestId('file-tile').first().click();
	await page.getByTestId('review-flag-button').click();
	await expect(page.getByTestId('reviewer')).toHaveValue('2');
	await page.getByTestId('review-send').click();
	await expect(page.getByTestId('review')).toHaveCount(0);
	await expect(page.getByTestId('review-flag-button')).toHaveAttribute('aria-label', 'In review');
	await page.getByTestId('review-flag-button').click();
	await expect(page.getByTestId('review')).toContainText('Owner asked Partner to review.');
	await page.keyboard.press('Escape');
	await page.getByTestId('file-back').click();
	await expect(page.getByTestId('review-flag').first()).toBeVisible();

	// The other person opens the app. The mocked /api/notifications gives the badge of the Profile button.
	const other = await browser.newContext();
	const otherPage = await other.newPage();
	await openMap(otherPage, other, baseURL!, server, PARTNER.id);
	await expect(otherPage.getByTestId('notify-badge')).toHaveText('1');
	await other.close();
});

test('?file=<id> opens the File on load', async ({ page, context, baseURL }) => {
	const server = new FilesServer();
	await openMap(page, context, baseURL!, server, USER.id, '/?file=2');
	await expect(page.getByTestId('file-view')).toBeVisible();
	await expect(page.getByTestId('file-title')).toHaveValue('North End');
});

test('expand shows AiF and the File side by side left of the tiles, and the File keeps its place', async ({ page, context, baseURL }) => {
	test.skip(isPhone(), DESKTOP_ONLY);
	const server = new FilesServer();
	server.files[0].body_md = 'Intro line.\n\n## Schools\n\nGood schools.\n\n## Commute\n\nShort drive.';
	await openMap(page, context, baseURL!, server);
	await page.getByTestId('file-tile').first().click();
	const view = page.getByTestId('file-view');
	// No "Show all": the intro shows, and each section is a folded part.
	await expect(page.getByTestId('file-full')).toContainText('Intro line.');
	await expect(view.locator('details[open]')).toHaveCount(0);
	await expect(view.locator('details summary')).toHaveText(['Schools', 'Commute']);
	await page.getByTestId('file-expand').click();
	await expect(view).toHaveAttribute('data-mode', 'wide');
	const aif = (await page.getByTestId('file-aif').boundingBox())!;
	const content = (await page.getByTestId('file-content').boundingBox())!;
	expect(aif.x + aif.width).toBeLessThanOrEqual(content.x + 1);
	// The tiles stay at the right edge. A tile slides back when the pointer leaves it.
	await page.mouse.move(10, 400);
	await expect.poll(async () => (await page.getByTestId('file-tile').first().boundingBox())!.x).toBeGreaterThanOrEqual(content.x + content.width - 1);
	// The same File view: the open sections stay open.
	await expect(view.locator('details summary')).toHaveText(['Schools', 'Commute']);
	await page.getByTestId('file-expand').click();
	await expect(view).toHaveAttribute('data-mode', 'panel');
	await expect(page.getByTestId('file-new-tab')).toHaveAttribute('href', '/file/1');
});

test('/file/<id> shows the File in its own tab with the tiles, and a tile switches the File', async ({ page, context, baseURL }) => {
	const server = new FilesServer();
	await mockApi(context);
	await server.install(context, USER.id);
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/file/1');
	const view = page.getByTestId('file-view');
	await expect(view).toHaveAttribute('data-mode', 'page');
	await expect(page.getByTestId('file-title')).toHaveValue('Boise house');
	await expect(page).toHaveTitle(/Boise house/);
	await expect(page.getByTestId('page-frame')).toHaveCount(0);
	// On a phone the tiles are in the Map tab.
	if (isPhone()) await view.getByRole('tab', { name: 'Map' }).click();
	await view.getByTestId('file-tile').nth(1).click();
	await expect(page).toHaveURL(/\/file\/2$/);
	await expect(page.getByTestId('file-title')).toHaveValue('North End');
	await expect(page.getByTestId('file-page-map')).toHaveAttribute('href', '/?file=2');
});

test('a listing link in a File opens the listing panel and the File stays with its scroll', async ({ page, context, baseURL }) => {
	test.skip(isPhone(), DESKTOP_ONLY);
	const server = new FilesServer();
	const filler = Array.from({ length: 40 }, (_, i) => `Line ${i + 1} of the intro.`).join('\n\n');
	server.files[0].body_md = `${filler}\n\nThe pick: [[listing:1]].`;
	await openMap(page, context, baseURL!, server);
	await page.getByTestId('file-tile').first().click();
	const scroll = page.getByTestId('file-scroll');
	const chip = page.getByTestId('file-view').locator('[data-chip="listing:1"]');
	await chip.scrollIntoViewIfNeeded();
	const before = await scroll.evaluate((el) => el.scrollTop);
	expect(before).toBeGreaterThan(0);
	await chip.click();
	const panel = page.getByTestId('listing-panel');
	await expect(panel).toBeVisible();
	// The File is still open, in the panel mode, with the same scroll offset.
	const view = page.getByTestId('file-view');
	await expect(view).toHaveAttribute('data-mode', 'panel');
	expect(await scroll.evaluate((el) => el.scrollTop)).toBe(before);
	await expect(chip).toBeInViewport();
	// The listing panel is left of the File panel.
	await expect.poll(async () => {
		const p = (await panel.boundingBox())!;
		const f = (await view.boundingBox())!;
		return p.x + p.width <= f.x + 1;
	}).toBe(true);
});

test('3 or more picked listings show as cards, and a card opens the listing', async ({ page, context, baseURL }) => {
	const server = new FilesServer();
	server.files[0].body_md = 'Top picks:\n- [[listing:1]] big yard\n- [[listing:2]] views\n- [[listing:3]] garage';
	const cards = [1, 2, 3].map((id) => ({ id, address: `${id} Test St`, city: 'Lehi', price: 400000 + id, beds: 3, baths: 2, sqft: 1800, status: 'active', lat: 40.4 + id / 100, lon: -111.85, thumb: null }));
	await openMap(page, context, baseURL!, server);
	await context.route('**/api/listings/cards?*', (r) => r.fulfill({ contentType: 'application/json', body: JSON.stringify({ cards }) }));
	await page.getByTestId('file-tile').first().click();
	const shown = page.getByTestId('file-view').getByTestId('listing-card');
	await expect(shown).toHaveCount(3);
	await expect(shown.first()).toContainText('$400,001');
	await expect(shown.first()).toContainText('3 bd · 2 ba · 1,800 sq ft');
	await shown.first().click();
	await expect(page.getByTestId('listing-panel')).toBeVisible();
	// On a desktop the File stays next to the listing. On a phone the listing replaces it.
	await expect(page.getByTestId('file-view')).toHaveCount(isPhone() ? 0 : 1);
});

/** Move the map, then click the point of a listing (a dot below the price zoom). */
async function clickListing(page: Page, lngLat: [number, number]) {
	type CamMap = { jumpTo(o: unknown): void; isMoving(): boolean; project(c: [number, number]): { x: number; y: number } };
	const box = (await page.getByTestId('map').boundingBox())!;
	// Let the eased move of an opened panel end, so the jump keeps the panel padding. Then click the dot.
	await expect(async () => {
		let last = -1;
		await expect
			.poll(async () => {
				const r = (await mapPadding(page))!.right;
				const still = r === last && !(await page.evaluate(() => (window as unknown as { __scoutMap: { map: CamMap } }).__scoutMap.map.isMoving()));
				last = r;
				return still;
			})
			.toBe(true);
		await page.evaluate((c) => (window as unknown as { __scoutMap: { map: CamMap } }).__scoutMap.map.jumpTo({ center: c, zoom: 10.5 }), lngLat);
		await waitForMap(page);
		const p = await page.evaluate((c) => (window as unknown as { __scoutMap: { map: CamMap } }).__scoutMap.map.project(c), lngLat);
		await page.mouse.click(box.x + p.x, box.y + p.y);
		await expect(page.getByTestId('listing-panel')).toBeVisible({ timeout: 2000 });
	}).toPass({ timeout: 20_000 });
}

test('a click on empty map or on a listing of no open File closes the File window', async ({ page, context, baseURL }) => {
	test.skip(isPhone(), DESKTOP_ONLY);
	const server = new FilesServer();
	await openMap(page, context, baseURL!, server);
	await waitForMap(page);
	const view = page.getByTestId('file-view');
	await page.getByTestId('file-tile').first().click();
	await expect(view).toBeVisible();
	await page.mouse.click(200, 650);
	await expect(view).toHaveCount(0);
	// Listing 1 is not in File 1. Its click closes the File and opens the listing panel.
	await page.getByTestId('file-tile').first().click();
	await expect(view).toBeVisible();
	await clickListing(page, [-111.88, 40.76]);
	await expect(page.getByTestId('listing-panel')).toBeVisible();
	await expect(view).toHaveCount(0);
});

test('a listing of the open File keeps the File, and the tiles of its Files slide half out', async ({ page, context, baseURL }) => {
	test.skip(isPhone(), DESKTOP_ONLY);
	const server = new FilesServer();
	server.files[0].body_md = 'Pick: [[listing:1]].';
	server.files[1].body_md = 'Also [[listing:1]].';
	await openMap(page, context, baseURL!, server);
	await waitForMap(page);
	const half = page.locator('li[data-pulled="half"]');
	await page.getByTestId('file-tile').first().click();
	await page.mouse.move(400, 400);
	await clickListing(page, [-111.88, 40.76]);
	await expect(page.getByTestId('listing-panel')).toBeVisible();
	await expect(page.getByTestId('file-view')).toBeVisible();
	// Both Files hold listing 1. Each tile slides half out, not fully.
	await expect(half).toHaveCount(2);
	const width = page.viewportSize()!.width;
	await expect.poll(async () => (await half.nth(1).boundingBox())!.x).toBeLessThan(width - 150);
	expect((await half.nth(1).boundingBox())!.x).toBeGreaterThan(width - 260);
	// The listing panel closes: the tiles slide back.
	await page.getByTestId('listing-panel').getByRole('button', { name: /close/i }).first().click();
	await expect(half).toHaveCount(0);
});

test('the map pill of a listing in a File gets a File tab in the File color', async ({ page, context, baseURL }) => {
	const server = new FilesServer();
	server.files[0].body_md = 'Pick: [[listing:1]].';
	server.files[1].body_md = 'Also [[listing:1]].';
	await openMap(page, context, baseURL!, server);
	await waitForMap(page);
	const pills = () =>
		page.evaluate(() => {
			const m = (window as unknown as { __scoutMap: { map: { querySourceFeatures(s: string): { properties: Record<string, unknown> }[] } } }).__scoutMap.map;
			return Object.fromEntries(m.querySourceFeatures('listings').map((f) => [String(f.properties.id), String(f.properties.pill)]));
		});
	// File 1 has hue 156, File 2 has hue 293 (tileLook.ts).
	await expect.poll(async () => (await pills())['1']).toContain('t156t293|');
});

test('a tile that slides out under a still pointer opens the File on a click, not its listing', async ({ page, context, baseURL }) => {
	test.skip(isPhone(), 'A phone has no hover. The strip opens the File.');
	const server = new FilesServer();
	server.files[1].body_md = 'Picks: [[listing:1]] and [[listing:3]].';
	const cards = [1, 3].map((id) => ({ id, address: `${id} Test St`, city: 'Lehi', price: 500000, beds: 3, baths: 2, sqft: 1800, status: 'active', lat: 40.7, lon: -111.8, thumb: null }));
	await openMap(page, context, baseURL!, server);
	await context.route('**/api/listings/cards?*', (r) => r.fulfill({ contentType: 'application/json', body: JSON.stringify({ cards }) }));
	const tile = page.getByTestId('file-tile').last();
	const addr = page.getByTestId('tile-address').first();
	// Find where the first address ends up when the tile is out.
	const b = (await tile.boundingBox())!;
	await page.mouse.move(b.x + 20, b.y + 20);
	await expect(addr).toBeVisible();
	await expect.poll(async () => (await tile.boundingBox())!.x).toBeLessThan(b.x - 220);
	const a = (await addr.boundingBox())!;
	await page.mouse.move(10, 400);
	await expect.poll(async () => (await tile.boundingBox())!.x).toBeGreaterThan(b.x - 2);
	// The pointer comes to rest on the peek at the height of that address. The address slides under it.
	const width = page.viewportSize()!.width;
	await page.mouse.move(width - 30, a.y + a.height / 2);
	await page.waitForTimeout(700);
	expect(await page.evaluate(([x, y]) => document.elementFromPoint(x, y)?.getAttribute('data-testid'), [width - 30, a.y + a.height / 2])).toBe('tile-address');
	await page.mouse.down();
	await page.mouse.up();
	await expect(page.getByTestId('file-view')).toBeVisible();
	await expect(page.getByTestId('file-title')).toHaveValue('North End');
	await expect(page.getByTestId('listing-panel')).toHaveCount(0);
});

test('a drag on the inner edge widens the File window, the map padding follows, and the width stays', async ({ page, context, baseURL }) => {
	test.skip(isPhone(), DESKTOP_ONLY);
	const server = new FilesServer();
	await openMap(page, context, baseURL!, server);
	await waitForMap(page);
	const view = page.getByTestId('file-view');
	await page.getByTestId('file-tile').first().click();
	await page.mouse.move(10, 400);
	await expect.poll(async () => (await mapPadding(page))!.right).toBeGreaterThan(600);
	const w0 = (await view.boundingBox())!.width;
	const pad0 = (await mapPadding(page))!.right;
	const edge = (await view.getByTestId('resize-edge').boundingBox())!;
	await page.mouse.move(edge.x + edge.width / 2, edge.y + edge.height / 2);
	await page.mouse.down();
	await page.mouse.move(edge.x - 60, edge.y + edge.height / 2, { steps: 4 });
	await page.mouse.move(edge.x - 120, edge.y + edge.height / 2, { steps: 4 });
	await page.mouse.up();
	await expect.poll(async () => Math.round((await view.boundingBox())!.width - w0)).toBeGreaterThan(100);
	await expect.poll(async () => (await mapPadding(page))!.right - pad0).toBeGreaterThan(100);
	// The width of this person stays after a reload.
	const w1 = (await view.boundingBox())!.width;
	await page.reload();
	await page.getByTestId('file-tile').first().click();
	await expect.poll(async () => Math.round((await view.boundingBox())!.width)).toBe(Math.round(w1));
});

test('Show more opens a tile downward with the executive summary and each listing, and it folds again', async ({ page, context, baseURL }) => {
	test.skip(isPhone(), 'A phone has no hover. The strip opens the File.');
	const server = new FilesServer();
	server.files[1].body_md = [1, 2, 3, 4, 5].map((id) => `[[listing:${id}]]`).join(' ');
	server.files[1].summary_md = 'Five listings. The best pick is [[listing:2]].';
	const cards = [1, 2, 3, 4, 5].map((id) => ({ id, address: `${id} Test St`, city: 'Lehi', price: 500000, beds: 3, baths: 2, sqft: 1800, status: 'active', lat: 40.7, lon: -111.8, thumb: null }));
	await openMap(page, context, baseURL!, server);
	await context.route('**/api/listings/cards?*', (r) => r.fulfill({ contentType: 'application/json', body: JSON.stringify({ cards }) }));
	const tile = page.getByTestId('file-tile').last();
	const b = (await tile.boundingBox())!;
	await page.mouse.move(b.x + 20, b.y + 20);
	const more = page.getByTestId('tile-show-more');
	await expect(more).toHaveText('Show more (+2)');
	await more.click();
	const panel = page.getByTestId('tile-panel');
	await expect(panel).toBeVisible();
	await expect(panel.getByTestId('tile-summary')).toContainText('Five listings. The best pick is 2 Test St.');
	await expect(panel.getByTestId('tile-address')).toHaveCount(5);
	// The File window does not open.
	await expect(page.getByTestId('file-view')).toHaveCount(0);
	await page.getByTestId('tile-show-less').click();
	await expect(panel).toHaveCount(0);
	// A pointer that stays away folds the open tile after a short time.
	await page.mouse.move(b.x + 20, b.y + 20);
	await page.getByTestId('tile-show-more').click();
	await expect(page.getByTestId('tile-panel')).toBeVisible();
	await page.mouse.move(10, 400);
	await expect(page.getByTestId('tile-panel')).toHaveCount(0);
	// The File window shows the summary folded at the top.
	await tile.click();
	const sum = page.getByTestId('file-summary');
	await expect(sum).toBeVisible();
	await expect(sum).not.toHaveAttribute('open', '');
	await sum.locator('summary').click();
	await expect(sum).toContainText('Five listings.');
});

/** Open the last tile with Show more. Its File holds listings 1 to 5. Return the tile panel. */
async function openTilePanel(page: Page, context: BrowserContext, baseURL: string) {
	const server = new FilesServer();
	server.files[1].body_md = [1, 2, 3, 4, 5].map((id) => `[[listing:${id}]]`).join(' ');
	server.files[1].summary_md = 'Five listings.';
	const cards = [1, 2, 3, 4, 5].map((id) => ({ id, address: `${id} Test St`, city: 'Lehi', price: 500000, beds: 3, baths: 2, sqft: 1800, status: 'active', lat: 40.7, lon: -111.8, thumb: null }));
	await openMap(page, context, baseURL, server);
	await context.route('**/api/listings/cards?*', (r) => r.fulfill({ contentType: 'application/json', body: JSON.stringify({ cards }) }));
	await waitForMap(page);
	const b = (await page.getByTestId('file-tile').last().boundingBox())!;
	await page.mouse.move(b.x + 20, b.y + 20);
	await page.getByTestId('tile-show-more').click();
	const panel = page.getByTestId('tile-panel');
	await expect(panel.getByTestId('tile-address')).toHaveCount(5);
	return panel;
}

/** Move the pointer over an address until its card shows (an address arms after the slide of the tile). */
async function hoverAddress(page: Page, addr: Locator): Promise<{ x: number; y: number }> {
	const box = (await addr.boundingBox())!;
	const at = { x: box.x + 30, y: box.y + box.height / 2 };
	await expect(async () => {
		await page.mouse.move(at.x - 4, at.y);
		await page.mouse.move(at.x, at.y);
		await expect(page.getByTestId('address-card')).toContainText((await addr.textContent())!.replace('⌂', '').trim(), { timeout: 500 });
	}).toPass();
	return at;
}

test('the address card sits next to the pointer at the height of the row, and follows the row', async ({ page, context, baseURL }) => {
	test.skip(isPhone(), 'A phone has no hover.');
	const panel = await openTilePanel(page, context, baseURL!);
	const addrs = panel.getByTestId('tile-address');
	const card = page.getByTestId('address-card');
	const p1 = await hoverAddress(page, addrs.nth(0));
	const c1 = (await card.boundingBox())!;
	// The tiles are at the right edge: the card flips to the left of the pointer, close to it.
	expect(c1.x + c1.width).toBeLessThanOrEqual(p1.x);
	expect(p1.x - (c1.x + c1.width)).toBeLessThan(30);
	expect(Math.abs(c1.y + c1.height / 2 - p1.y)).toBeLessThan(4);
	const p3 = await hoverAddress(page, addrs.nth(2));
	const c3 = (await card.boundingBox())!;
	expect(c3.y - c1.y).toBeCloseTo(p3.y - p1.y, 0);
	expect(c3.y).toBeGreaterThanOrEqual(0);
	expect(c3.y + c3.height).toBeLessThanOrEqual(page.viewportSize()!.height);
});

test('a click on an address of an open tile folds the tile, closes the card and shows the listing panel in full', async ({ page, context, baseURL }) => {
	test.skip(isPhone(), 'A phone has no hover.');
	const panel = await openTilePanel(page, context, baseURL!);
	const addr = panel.getByTestId('tile-address').first();
	await hoverAddress(page, addr);
	await addr.click();
	const pane = page.getByTestId('listing-panel');
	await expect(pane).toBeVisible();
	await expect(page.getByTestId('tile-panel')).toHaveCount(0);
	await expect(page.getByTestId('address-card')).toHaveCount(0);
	// The File of the listing shows half out, and the listing panel sits left of it with no overlap.
	const half = page.locator('li[data-pulled="half"]');
	await expect(half).toHaveCount(1);
	await expect
		.poll(async () => {
			const p = (await pane.boundingBox())!;
			const t = (await half.boundingBox())!;
			return p.x + p.width <= t.x + 1;
		})
		.toBe(true);
	// Nothing covers the close button of the panel.
	const close = (await pane.getByRole('button', { name: 'Close' }).first().boundingBox())!;
	const hit = await page.evaluate(([x, y]) => document.elementFromPoint(x, y)?.closest('[data-testid="listing-panel"]') !== null, [close.x + close.width / 2, close.y + close.height / 2]);
	expect(hit).toBe(true);
});

test('a listing that the filters hide still shows when it opens from a tile, and its half tile never covers the pane', async ({ page, context, baseURL }) => {
	test.skip(isPhone(), 'A phone has no hover.');
	const panel = await openTilePanel(page, context, baseURL!);
	// Listing 2 is out of the price band: the filters hide it on the map.
	expect(await rendered(page, ['listings-pinned'])).toBe(0);
	const addr = panel.getByTestId('tile-address').nth(1);
	await hoverAddress(page, addr);
	await addr.click();
	const pane = page.getByTestId('listing-panel');
	await expect(pane).toBeVisible();
	// The selected listing always shows: a pinned pill with the filtered-out look.
	await expect.poll(() => rendered(page, ['listings-pinned'])).toBe(1);
	const half = page.locator('li[data-pulled="half"]');
	await expect(half).toHaveCount(1);
	// The pointer goes over the tile, leaves it, and rests on it again. The tile stays half out, right of the pane.
	await page.waitForTimeout(600);
	const t0 = (await half.boundingBox())!;
	await page.mouse.move(t0.x + 30, t0.y + 30);
	await page.mouse.move(200, 300);
	await page.mouse.move(t0.x + 30, t0.y + 30);
	await page.waitForTimeout(600);
	const p = (await pane.boundingBox())!;
	const t = (await half.boundingBox())!;
	expect(p.x + p.width).toBeLessThanOrEqual(t.x + 1);
	const close = (await pane.getByRole('button', { name: 'Close' }).first().boundingBox())!;
	const hit = await page.evaluate(([x, y]) => document.elementFromPoint(x, y)?.closest('[data-testid="listing-panel"]') !== null, [close.x + close.width / 2, close.y + close.height / 2]);
	expect(hit).toBe(true);
});

test('a tile with new research pulses until the person opens its File, and the stack has no number badge', async ({ page, context, baseURL }) => {
	const server = new FilesServer();
	server.files[1].researchNew = true;
	await openMap(page, context, baseURL!, server);
	const fresh = page.locator('li[data-fresh="research"]');
	await expect(fresh).toHaveCount(1);
	await expect(fresh.getByTestId('file-tile')).toContainText('North End');
	// The spine of the tile pulses (or shows a still ring with reduced motion).
	expect(await fresh.locator('.spine').evaluate((el) => getComputedStyle(el).animationName)).toContain('fresh');
	await expect(page.getByTestId('files-badge')).toHaveCount(0);
	await fresh.getByTestId('file-tile').click();
	await expect(page.getByTestId('file-title')).toHaveValue('North End');
	await expect(page.locator('li[data-fresh="research"]')).toHaveCount(0);
});
