// CH-9 browser checks: Plan tabs, Scouting plan cards and filters, archive and undo, add note, disagreements,
// the "Plan notes" map layer and the Plan section of the listing panel. The tests answer each /api/ request.
import { expect, test, type BrowserContext, type Route } from '@playwright/test';
import { guardNetwork, mockApi, noHorizontalScroll, recordCsp, rendered, waitForMap } from './helpers';

const MILLCREEK = { id: 7, slug: 'millcreek', name: 'Millcreek', kind: 'city', region: 'utah' };
const BOISE = { id: 9, slug: 'boise', name: 'Boise', kind: 'city', region: 'boise' };
const PIN = { lat: 40.76, lon: -111.88 };

interface MockNote {
	note_id: number;
	person: string;
	author_user_id: number;
	client: string;
	client_label: string;
	origin: string;
	ai_saved: boolean;
	kind: string;
	stance: string | null;
	title: string;
	note_text: string;
	topics: string[];
	subject_kind: string | null;
	subject_name: string | null;
	links: { type: string; id: number; name: string }[];
	status: string;
	replaces_note_id: null;
	created_at: string;
	updated_at: string;
	date: string;
	summary_line: string;
	can_replace: boolean;
	map_point: { lat: number; lon: number; source: string } | null;
}

function note(p: Partial<MockNote> & Pick<MockNote, 'note_id' | 'title' | 'author_user_id' | 'client' | 'date'>): MockNote {
	const person = p.author_user_id === 1 ? 'Owner' : 'Anna';
	const labels: Record<string, string> = { ui: 'Scout app', gemini: 'Gemini', claude: 'Claude' };
	return {
		person,
		client_label: labels[p.client] ?? p.client,
		origin: p.client === 'ui' ? 'typed' : 'ai_saved',
		ai_saved: p.client !== 'ui',
		kind: 'opinion',
		stance: null,
		note_text: '',
		topics: [],
		subject_kind: null,
		subject_name: null,
		links: [],
		status: 'active',
		replaces_note_id: null,
		created_at: `${p.date}T18:00:00Z`,
		updated_at: `${p.date}T18:00:00Z`,
		summary_line: `${person} (${labels[p.client] ?? p.client}, ${p.date}) notes: ${p.title}`,
		can_replace: p.author_user_id === 1,
		map_point: null,
		...p
	};
}

function fixtureNotes(): MockNote[] {
	return [
		note({ note_id: 314, title: 'Ask about the school boundaries', author_user_id: 1, client: 'claude', date: '2026-11-13', kind: 'question', topics: ['schools'] }),
		note({ note_id: 313, title: 'Boise schools look fine', author_user_id: 2, client: 'claude', date: '2026-11-12', stance: 'likes', topics: ['schools'], links: [{ type: 'area', id: 9, name: 'Boise' }], map_point: { lat: 43.6, lon: -116.2, source: 'area' } }),
		note({ note_id: 312, title: 'Millcreek traffic is bad', author_user_id: 1, client: 'ui', date: '2026-11-11', stance: 'dislikes', links: [{ type: 'area', id: 7, name: 'Millcreek' }], map_point: { ...PIN, source: 'area' } }),
		note({
			note_id: 311,
			title: 'Oakwood Elementary is very good',
			note_text: 'We read the school pages together. <img src=x onerror=alert(1)>',
			author_user_id: 2,
			client: 'gemini',
			date: '2026-11-10',
			stance: 'likes',
			topics: ['schools'],
			subject_kind: 'school',
			subject_name: 'Oakwood Elementary',
			links: [{ type: 'area', id: 7, name: 'Millcreek' }],
			map_point: { ...PIN, source: 'area' }
		})
	];
}

const META = {
	viewer_id: 1,
	topics: [
		{ key: 'schools', label: 'Schools' },
		{ key: 'commute', label: 'Commute' }
	],
	persons: [
		{ id: 1, display_name: 'Owner', active: true },
		{ id: 2, display_name: 'Anna', active: true }
	],
	clients: [
		{ key: 'claude', label: 'Claude' },
		{ key: 'gemini', label: 'Gemini' },
		{ key: 'ui', label: 'Scout app' }
	],
	kinds: ['opinion', 'fact', 'decision', 'question', 'criterion'],
	stances: ['likes', 'dislikes', 'mixed', 'neutral'],
	subject_kinds: ['school', 'street', 'employer', 'other']
};

/** Answer the Plan API with a small in-memory store. The store applies the filters like the server. */
async function mockPlan(ctx: BrowserContext) {
	const notes = fixtureNotes();
	const state = { queries: [] as string[], posts: [] as { path: string; body: unknown; csrf: string | null }[] };
	await ctx.route(/\/api\/(plan|areas)/, async (route: Route) => {
		const req = route.request();
		const url = new URL(req.url());
		const path = url.pathname;
		const json = (status: number, body: unknown) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
		if (req.method() === 'POST') state.posts.push({ path, body: req.postDataJSON(), csrf: req.headers()['x-csrf-token'] ?? null });
		if (path === '/api/areas') return json(200, { areas: [MILLCREEK, BOISE] });
		if (path === '/api/plan/meta') return json(200, META);
		if (path === '/api/plan/notes' && req.method() === 'GET') {
			state.queries.push(url.search);
			const q = url.searchParams;
			const st = q.get('state') ?? 'active';
			const out = notes.filter((n) => {
				if (n.status !== st) return false;
				if (q.get('area') && !n.links.some((l) => l.type === 'area' && String(l.id) === q.get('area'))) return false;
				if (q.get('topic') && !n.topics.includes(q.get('topic')!)) return false;
				const a = q.get('author');
				if (a === 'me' && n.author_user_id !== 1) return false;
				if (a && a !== 'me' && String(n.author_user_id) !== a) return false;
				if (q.get('client') && n.client !== q.get('client')) return false;
				if (q.get('stance') && n.stance !== q.get('stance')) return false;
				if (q.get('kind') && n.kind !== q.get('kind')) return false;
				if (q.get('text') && !n.title.toLowerCase().includes(q.get('text')!.toLowerCase())) return false;
				return true;
			});
			return json(200, { notes: out, next_cursor: null });
		}
		if (path === '/api/plan/notes' && req.method() === 'POST') {
			const body = req.postDataJSON() as { title: string; topics: string[]; links: { type: string; id: number }[] };
			const n = note({ note_id: 400 + notes.length, title: body.title, author_user_id: 1, client: 'ui', date: '2026-11-14', topics: body.topics });
			notes.unshift(n);
			return json(201, { status: 'saved', note: n });
		}
		const m = /^\/api\/plan\/notes\/(\d+)(?:\/(archive|restore))?$/.exec(path);
		if (m) {
			const n = notes.find((x) => x.note_id === Number(m[1]));
			if (!n) return json(404, { detail: 'The note does not exist.' });
			if (m[2] === 'archive') n.status = 'archived';
			if (m[2] === 'restore') n.status = 'active';
			return json(200, { note: n });
		}
		if (path === '/api/plan/disagreements') {
			const pair = { link: { type: 'area', id: 7, name: 'Millcreek' }, likes_note_ids: [311], dislikes_note_ids: [312], summary: 'Anna likes Millcreek. Owner dislikes Millcreek.' };
			return json(200, { disagreements: [pair], notes: notes.filter((x) => x.note_id === 311 || x.note_id === 312) });
		}
		if (path === '/api/plan/notes.geojson') {
			const features = notes
				.filter((n) => n.status === 'active' && n.map_point)
				.map((n) => ({
					type: 'Feature',
					id: n.note_id,
					geometry: { type: 'Point', coordinates: [n.map_point!.lon, n.map_point!.lat] },
					properties: {
						note_id: n.note_id,
						title: n.title,
						person: n.person,
						author_user_id: n.author_user_id,
						client: n.client,
						client_label: n.client_label,
						ai_saved: n.ai_saved,
						kind: n.kind,
						stance: n.stance,
						date: n.date,
						pin_source: 'area',
						pin_name: n.links[0]?.name ?? null,
						link_count: n.links.length
					}
				}));
			return json(200, { type: 'FeatureCollection', features });
		}
		if (path === '/api/plan/context') {
			const oak = notes.find((x) => x.note_id === 311)!;
			return json(200, {
				subject: { type: 'listing', id: 1 },
				you_are: 'Owner',
				other_person: 'Anna',
				notes_from_other_person: [
					{
						note_id: 311,
						person: 'Anna',
						client: 'gemini',
						client_label: 'Gemini',
						kind: 'opinion',
						stance: 'likes',
						topics: ['schools'],
						summary_line: 'Anna (Gemini, 2026-11-10) likes Millcreek: Oakwood Elementary is very good',
						note_text: oak.note_text,
						why_matched: 'Oakwood Elementary serves this listing. This listing is in Millcreek.',
						score: 85,
						rank: 0
					}
				],
				notes_from_you: [],
				household_criteria: [],
				disagreements: [{ link: { type: 'area', id: 7, name: 'Millcreek' }, summary: 'Anna likes Millcreek. Owner dislikes Millcreek.', note_ids: [311, 312] }],
				notes_matched: 1
			});
		}
		return json(404, { detail: 'No Plan mock for this path.' });
	});
	return state;
}

async function setup(context: BrowserContext, baseURL: string) {
	await mockApi(context);
	// Playwright checks the last route first, so the Plan routes win over the 404 of mockApi.
	const plan = await mockPlan(context);
	await guardNetwork(context, baseURL, 'mock');
	return plan;
}

function cardIds(page: import('@playwright/test').Page) {
	return page.getByTestId('note-list').getByTestId('note-card').evaluateAll((els) => els.map((e) => Number(e.getAttribute('data-note-id'))));
}

test.beforeEach(async ({ page }) => {
	await recordCsp(page);
});

test('the Plan destination has the tabs Notes, Journal, Profile and Threads', async ({ page, context, baseURL }) => {
	await setup(context, baseURL!);
	await page.goto('/plan');
	const tabs = page.getByRole('navigation', { name: 'Plan' });
	for (const name of ['Notes', 'Journal', 'Profile', 'Threads']) await expect(tabs.getByRole('link', { name })).toBeVisible();
	await tabs.getByRole('link', { name: 'Journal' }).click();
	await expect(page.getByRole('heading', { level: 1, name: 'Scouting journal' })).toBeVisible();
	await tabs.getByRole('link', { name: 'Profile' }).click();
	await expect(page.getByRole('heading', { level: 1, name: 'Profile' })).toBeVisible();
	await tabs.getByRole('link', { name: 'Notes' }).click();
	await expect(page.getByRole('heading', { name: 'Scouting plan' })).toBeVisible();
});

test('each card shows the person, the client and the date, and note text stays text', async ({ page, context, baseURL }) => {
	await setup(context, baseURL!);
	await page.goto('/plan');
	await expect.poll(() => cardIds(page)).toEqual([314, 313, 312, 311]);
	const card = page.locator('[data-testid="note-list"] [data-note-id="311"]');
	await expect(card.getByTestId('note-person')).toHaveText('Anna');
	await expect(card.getByTestId('note-client')).toHaveText('Gemini');
	await expect(card.getByTestId('note-date')).toHaveText('2026-11-10');
	await expect(card.getByTestId('ai-saved')).toHaveText('AI saved');
	await expect(card.getByTestId('note-link')).toHaveText('area: Millcreek');
	await expect(card).toContainText('<img src=x onerror=alert(1)>');
	expect(await page.locator('img').count()).toBe(0);
	const own = page.locator('[data-testid="note-list"] [data-note-id="312"]');
	await expect(own.getByTestId('note-client')).toHaveText('Scout app');
	await expect(own.getByTestId('ai-saved')).toHaveCount(0);
	await expect(own.getByRole('button', { name: 'Replace' })).toBeVisible();
	await expect(card.getByRole('button', { name: 'Replace' })).toHaveCount(0);
	await noHorizontalScroll(page);
});

test('filters by area, topic, person, client and stance return the right notes', async ({ page, context, baseURL }) => {
	const plan = await setup(context, baseURL!);
	await page.goto('/plan');
	await expect.poll(() => cardIds(page)).toEqual([314, 313, 312, 311]);

	await page.getByTestId('filter-area').selectOption('7');
	await expect.poll(() => cardIds(page)).toEqual([312, 311]);
	expect(plan.queries.at(-1)).toBe('?area=7');
	await page.getByTestId('filter-stance').selectOption('likes');
	await expect.poll(() => cardIds(page)).toEqual([311]);
	expect(plan.queries.at(-1)).toBe('?area=7&stance=likes');

	await page.getByRole('button', { name: 'Clear filters' }).click();
	await expect.poll(() => cardIds(page)).toEqual([314, 313, 312, 311]);
	await page.getByTestId('filter-topic').selectOption('schools');
	await expect.poll(() => cardIds(page)).toEqual([314, 313, 311]);

	await page.getByRole('button', { name: 'Clear filters' }).click();
	await page.getByTestId('filter-person').selectOption('2');
	await expect.poll(() => cardIds(page)).toEqual([313, 311]);
	await page.getByTestId('filter-person').selectOption('me');
	await expect.poll(() => cardIds(page)).toEqual([314, 312]);

	await page.getByRole('button', { name: 'Clear filters' }).click();
	await page.getByTestId('filter-client').selectOption('gemini');
	await expect.poll(() => cardIds(page)).toEqual([311]);
	await page.getByTestId('filter-client').selectOption('claude');
	await expect.poll(() => cardIds(page)).toEqual([314, 313]);

	await page.getByRole('button', { name: 'Clear filters' }).click();
	await page.getByTestId('filter-stance').selectOption('dislikes');
	await expect.poll(() => cardIds(page)).toEqual([312]);
	await page.getByTestId('filter-kind').selectOption('question');
	await expect.poll(() => cardIds(page)).toEqual([]);
	await expect(page.getByTestId('no-notes')).toHaveText('No note matches the filters.');

	await page.getByRole('button', { name: 'Clear filters' }).click();
	await page.getByRole('searchbox', { name: 'Search the notes' }).fill('traffic');
	await page.getByRole('button', { name: 'Search' }).click();
	await expect.poll(() => cardIds(page)).toEqual([312]);
	expect(plan.queries.at(-1)).toBe('?text=traffic');
});

test('archive and undo work', async ({ page, context, baseURL }) => {
	const plan = await setup(context, baseURL!);
	await page.goto('/plan');
	await expect.poll(() => cardIds(page)).toEqual([314, 313, 312, 311]);
	await page.locator('[data-testid="note-list"] [data-note-id="311"]').getByTestId('archive').click();
	await expect.poll(() => cardIds(page)).toEqual([314, 313, 312]);
	await expect(page.getByTestId('undo-toast')).toContainText('Oakwood Elementary is very good');
	await page.getByTestId('undo').click();
	await expect.poll(() => cardIds(page)).toEqual([314, 313, 312, 311]);
	const posts = plan.posts.map((p) => p.path);
	expect(posts).toEqual(['/api/plan/notes/311/archive', '/api/plan/notes/311/restore']);
	for (const p of plan.posts) expect(p.csrf).not.toBeNull();

	// The Archived view lists archived notes with Restore.
	await page.locator('[data-testid="note-list"] [data-note-id="312"]').getByTestId('archive').click();
	await expect.poll(() => cardIds(page)).toEqual([314, 313, 311]);
	await page.getByTestId('filter-archived').click();
	await expect.poll(() => cardIds(page)).toEqual([312]);
	await page.locator('[data-testid="note-list"] [data-note-id="312"]').getByTestId('restore').click();
	await expect.poll(() => cardIds(page)).toEqual([]);
});

test('add note sends a typed note and the list shows it', async ({ page, context, baseURL }) => {
	const plan = await setup(context, baseURL!);
	await page.goto('/plan?add=area:7');
	const form = page.getByTestId('note-form');
	await expect(form).toBeVisible();
	await expect(form).toContainText('area: Millcreek');
	await form.getByLabel('Title').fill('Sugar House has good coffee');
	await form.getByRole('button', { name: 'Schools' }).click();
	await form.getByRole('button', { name: 'Save' }).click();
	await expect(form).toHaveCount(0);
	await expect(page.locator('[data-testid="note-list"] [data-testid="note-card"]').first()).toContainText('Sugar House has good coffee');
	const post = plan.posts.find((p) => p.path === '/api/plan/notes');
	expect(post?.body).toMatchObject({ title: 'Sugar House has good coffee', topics: ['schools'], links: [{ type: 'area', id: 7 }] });
	// The request never sets the person, the client or the origin.
	expect(Object.keys(post!.body as object)).not.toContain('client');
	expect(Object.keys(post!.body as object)).not.toContain('origin');
});

test('the Disagreements filter shows pairs of opposite stances', async ({ page, context, baseURL }) => {
	await setup(context, baseURL!);
	await page.goto('/plan');
	await page.getByTestId('filter-disagreements').click();
	const pair = page.getByTestId('disagreement');
	await expect(pair).toHaveCount(1);
	await expect(pair).toContainText('Anna likes Millcreek. Owner dislikes Millcreek.');
	await expect(pair.locator('[data-note-id="311"]')).toBeVisible();
	await expect(pair.locator('[data-note-id="312"]')).toBeVisible();
});

test('the map layer shows a pin for each linked note, and a pin opens its notes', async ({ page, context, baseURL }) => {
	await setup(context, baseURL!);
	await page.goto('/?c=40.76000,-111.88000,15&layers=plan_notes&sel=note:311');
	await waitForMap(page, 'openfreemap');
	await expect(page.getByTestId('chip-plan-notes')).toHaveText(/Plan notes \(3\)/);
	const ids = await page.evaluate(() => {
		const m = (window as unknown as { __scoutMap: { map: { querySourceFeatures(s: string): { id?: number; properties: { cluster?: boolean; note_id?: number } }[] } } }).__scoutMap.map;
		return m.querySourceFeatures('plan-notes').map((f) => f.properties.note_id ?? -1);
	});
	expect(ids.length).toBeGreaterThan(0);
	await expect.poll(() => rendered(page, ['plan-notes-clusters', 'plan-notes-points'])).toBeGreaterThan(0);
	// The link selects note 311. The panel shows it with the person, the client and the date.
	const panel = page.getByTestId('detail-panel');
	await expect(panel.getByTestId('plan-pins').locator('[data-note-id="311"]')).toContainText('Anna · Gemini · 2026-11-10');
	await panel.getByRole('button', { name: 'Close' }).click();

	// A click on the shared Millcreek point lists both notes of that point.
	const box = await page.getByTestId('map').boundingBox();
	const point = await page.evaluate(() => {
		const m = (window as unknown as { __scoutMap: { map: { project(c: [number, number]): { x: number; y: number } } } }).__scoutMap.map;
		return m.project([-111.88, 40.76]);
	});
	await page.mouse.click(box!.x + point.x, box!.y + point.y);
	await expect(panel.getByTestId('plan-pins').locator('li')).toHaveCount(2);
	await expect(panel.getByTestId('plan-pins')).toContainText('Millcreek traffic is bad');

	await page.getByTestId('chip-plan-notes').click();
	await expect.poll(() => rendered(page, ['plan-notes-clusters', 'plan-notes-points'])).toBe(0);
});

test('the listing panel shows the notes of the context function', async ({ page, context, baseURL }) => {
	await setup(context, baseURL!);
	await page.goto('/');
	await waitForMap(page, 'openfreemap');
	// Hide the note pins, so that the click opens the listing under them.
	await page.getByTestId('chip-plan-notes').click();
	await page.evaluate(() => {
		const m = (window as unknown as { __scoutMap: { map: { jumpTo(o: unknown): void } } }).__scoutMap.map;
		m.jumpTo({ center: [-111.88, 40.76], zoom: 15 });
	});
	await waitForMap(page, 'openfreemap');
	const box = await page.getByTestId('map').boundingBox();
	const point = await page.evaluate(() => {
		const m = (window as unknown as { __scoutMap: { map: { project(c: [number, number]): { x: number; y: number } } } }).__scoutMap.map;
		return m.project([-111.88, 40.76]);
	});
	await page.mouse.click(box!.x + point.x, box!.y + point.y);
	const section = page.getByTestId('listing-panel').getByTestId('plan-section');
	await expect(section.getByTestId('plan-section-note')).toHaveCount(1);
	await expect(section).toContainText('Anna (Gemini, 2026-11-10) likes Millcreek: Oakwood Elementary is very good');
	await expect(section).toContainText('Oakwood Elementary serves this listing.');
	await expect(section.getByTestId('plan-disagreement')).toHaveText('Anna likes Millcreek. Owner dislikes Millcreek.');
	await expect(section.getByTestId('plan-add')).toHaveAttribute('href', '/plan?add=listing:1');
	expect(await page.locator('img').count()).toBe(0);
});

test('a note link opens the note in the Plan tab', async ({ page, context, baseURL }) => {
	await setup(context, baseURL!);
	await page.goto('/plan?note=313');
	const opened = page.getByTestId('opened-note');
	await expect(opened.getByTestId('note-card')).toHaveAttribute('data-note-id', '313');
	await expect(opened.getByTestId('show-on-map')).toHaveAttribute('href', '/?c=43.60000,-116.20000,15&layers=plan_notes&sel=note:313');
});
