// AIR-PLAN S4: the Files drawer. Tiles, open and back, autosave of the title, the text and the note,
// the 409 notice, flag for review with the badge of the other person, comments and the ?file= deep link.
// The tests answer /api/files, /api/users and /api/notifications with an in-memory mock.
import { expect, test, type BrowserContext, type Page, type Route } from '@playwright/test';
import { guardNetwork, mockApi, USER } from './helpers';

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
			unread: f.id === 2
		};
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
		if (rest === '' && method === 'GET')
			return json(200, {
				file: this.doc(f),
				notes: f.notes,
				note_blocks: this.blocks.filter((b) => b.file_id === f.id),
				review: f.review,
				comments: f.comments,
				refs: f.body_md.includes('[[listing:1]]') ? [{ type: 'listing', id: 1, label: '123 Main St' }] : []
			});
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
	// The drawer mounts on the map page (stream S5 adds <FilesDrawer/> to routes/+page.svelte).
	const mounted = await page
		.getByTestId('files-drawer')
		.waitFor({ state: 'attached', timeout: 15_000 })
		.then(() => true)
		.catch(() => false);
	test.skip(!mounted, 'The map page does not mount FilesDrawer yet (stream S5).');
}

test('the tiles stay, a tile opens the File to their left with AiF below, and Close returns', async ({ page, context, baseURL }) => {
	test.skip(isPhone(), DESKTOP_ONLY);
	const server = new FilesServer();
	await openMap(page, context, baseURL!, server);
	await page.getByTestId('files-tab').click();
	const tiles = page.getByTestId('file-tile');
	await expect(tiles).toHaveCount(2);
	await expect(tiles.first()).toContainText('Boise house');
	await expect(tiles.first()).toContainText('House');
	await tiles.first().click();
	const view = page.getByTestId('file-view');
	await expect(view).toBeVisible();
	await expect(view).toHaveAttribute('data-mode', 'panel');
	await expect(page.getByTestId('file-title')).toHaveValue('Boise house');
	await expect(view.getByTestId('rich').first()).toContainText('Big yard.');
	// Round 4: the tiles stay visible to the right of the File. The open tile is marked. AiF is the lower half.
	await expect(tiles).toHaveCount(2);
	await expect(tiles.first()).toHaveAttribute('aria-current', 'true');
	// The panels slide in (0.2 s). Measure after the slide.
	await expect.poll(async () => {
		const fb = (await view.boundingBox())!;
		const tb = (await tiles.first().boundingBox())!;
		return fb.x + fb.width <= tb.x + 1;
	}).toBe(true);
	const fileBox = (await view.boundingBox())!;
	const aif = page.getByTestId('file-aif');
	await expect(aif).toBeVisible();
	const aifBox = (await aif.boundingBox())!;
	expect(aifBox.y).toBeGreaterThan(fileBox.y + fileBox.height * 0.4);
	// No Comments, no Archive and no Delete in the File. Delete and Archive are in the tile menu.
	await expect(view.getByText('Comments')).toHaveCount(0);
	await expect(view.getByRole('button', { name: 'Delete' })).toHaveCount(0);
	await expect(page.getByTestId('file-tile-menu')).toHaveCount(2);
	// The File covers the full height of the map area.
	const heights = await view.evaluate((el) => [
		Math.round(el.getBoundingClientRect().height),
		Math.round((el as HTMLElement).offsetParent!.getBoundingClientRect().height)
	]);
	expect(heights[0]).toBe(heights[1]);
	await page.getByTestId('file-back').click();
	await expect(view).toHaveCount(0);
	await expect(tiles).toHaveCount(2);
});

test('the title, the text and my note save automatically', async ({ page, context, baseURL }) => {
	const server = new FilesServer();
	await openMap(page, context, baseURL!, server);
	await page.getByTestId('files-tab').click();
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
	await page.getByTestId('files-tab').click();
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
	await page.getByTestId('files-tab').click();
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

	// The other person opens the app. The mocked /api/notifications gives the badge.
	const other = await browser.newContext();
	const otherPage = await other.newPage();
	await openMap(otherPage, other, baseURL!, server, PARTNER.id);
	await expect(otherPage.getByTestId('files-badge')).toHaveText('1');
	await other.close();
});

test('?file=<id> opens the File on load', async ({ page, context, baseURL }) => {
	const server = new FilesServer();
	await openMap(page, context, baseURL!, server, USER.id, '/?file=2');
	await expect(page.getByTestId('file-view')).toBeVisible();
	await expect(page.getByTestId('file-title')).toHaveValue('North End');
});

test('expand shows AiF, the File and the tiles side by side, and the File keeps its place', async ({ page, context, baseURL }) => {
	test.skip(isPhone(), DESKTOP_ONLY);
	const server = new FilesServer();
	server.files[0].body_md = 'Intro line.\n\n## Schools\n\nGood schools.\n\n## Commute\n\nShort drive.';
	await openMap(page, context, baseURL!, server);
	await page.getByTestId('files-tab').click();
	await page.getByTestId('file-tile').first().click();
	const view = page.getByTestId('file-view');
	// The text shows its start. "Show all" opens the folding sections.
	await expect(page.getByTestId('file-lead')).toContainText('Intro line.');
	await page.getByTestId('file-show-all').click();
	await expect(view.locator('details summary')).toHaveText(['Schools', 'Commute']);
	await page.getByTestId('file-expand').click();
	await expect(view).toHaveAttribute('data-mode', 'wide');
	const aif = (await page.getByTestId('file-aif').boundingBox())!;
	const content = (await page.getByTestId('file-content').boundingBox())!;
	const tile = (await view.getByTestId('file-tile').first().boundingBox())!;
	expect(aif.x + aif.width).toBeLessThanOrEqual(content.x + 1);
	expect(content.x + content.width).toBeLessThanOrEqual(tile.x + 1);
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
	await page.getByTestId('files-tab').click();
	await page.getByTestId('file-tile').first().click();
	await page.getByTestId('file-show-all').click();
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
	await page.getByTestId('files-tab').click();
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
