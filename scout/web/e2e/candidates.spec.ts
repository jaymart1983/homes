// AG-9 browser checks (subsystem-ai-agents.md section 12, row AG-9), with fixture data:
// - Chips show the four colors. The lists New (with its filters), Weak matches, Favorite and Not for us
//   show the right rows. Each card shows the fixed label.
// - A chip opens the gallery at the photo_key after a reorder. A gone photo shows "photo removed".
// - "Favorite" and "Not for us" send the decision. "Wrong" sends feedback.
// - The report tab renders each section and links refs to panels. An allowlisted web link has
//   rel="noopener noreferrer". An unverified source renders as plain text.
// - CSP test: no page loads a portal URL.
// The tests answer each API request. The signed photo proxy gets a test image.
import { expect, test, type BrowserContext, type Page, type Route } from '@playwright/test';
import { cspViolations, guardNetwork, mockApi, noHorizontalScroll, recordCsp } from './helpers';

const PROXY = 'https://img.scoutguide.net';
const PORTAL_HOSTS = /redfin\.com|zillow\.com|realtor\.com|homes\.com|trulia\.com|cdn-redfin\.com|rdcpix\.com|zillowstatic\.com/;
const PORTAL_PAGE = 'https://www.redfin.com/UT/Lehi/1-Test-St/home/1';
const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=', 'base64');
const COLORS = { yes: 'rgb(46, 125, 50)', unclear: 'rgb(178, 106, 0)', not_shown: 'rgb(107, 114, 128)', no: 'rgb(179, 38, 30)' };

function chip(id: number, key: string, verdict: string, extra: Record<string, unknown> = {}) {
	return {
		finding_id: id,
		criterion_id: id,
		key,
		label: key === 'html' ? '<img src=x onerror=alert(1)> view' : key.replace('_', ' '),
		importance: 'must',
		stage: 'verify',
		model: 'claude-opus-5-5',
		verdict,
		confidence: 'high',
		reason: `Reason for ${key}.`,
		basis: 'photo',
		created_at: '2026-11-14T10:00:00Z',
		evidence: [],
		photo_removed: false,
		my_feedback: null,
		wrong_count: 0,
		...extra
	};
}

function card(id: number, state: string | null, extra: Record<string, unknown> = {}) {
	return {
		listing: { id, address_line: `${id} Test St`, unit: null, city: 'Lehi', state: 'UT', postal_code: '84043', area: 'Lehi', status: 'active', list_price: 700000 + id, beds: 4, baths: 3, sqft: 3000, list_date: '2026-11-10' },
		saved_search_id: 4,
		saved_search_name: 'View homes',
		candidate_id: state === null ? null : 100 + id,
		screen_item_id: state === null ? 200 + id : null,
		state,
		result: state === null ? 'weak' : null,
		verified: true,
		not_shown: false,
		score: 7,
		reason: 'new',
		reviewed_at: '2026-11-14T10:00:00Z',
		decided_by: null,
		decided_at: null,
		cover: { seq: 0, medium: `${PROXY}/r/m/photo/48/c_${id}.jpg?e=1&s=x` },
		chips: [],
		marks: [],
		research: null,
		label: 'AI finding. Check the photo.',
		...extra
	};
}

// The key k_a was at position 0 at the review. The listing agent moved it to position 2.
const EVIDENCE = { photo_key: 'k_a', status: 'ok', seq: 2, seq_at_review: 0, region: 'left half', box: { x: 0.1, y: 0.2, w: 0.3, h: 0.4 } };
const GONE = { photo_key: 'k_gone', status: 'removed', seq: null, seq_at_review: 3, region: null, box: null };

function fixture() {
	return {
		new: [
			card(1, 'new', {
				chips: [
					chip(11, 'big_windows', 'yes', { evidence: [EVIDENCE] }),
					chip(12, 'mountain_view', 'unclear', { evidence: [GONE], photo_removed: true }),
					chip(13, 'open_kitchen', 'not_shown'),
					chip(14, 'html', 'no', { evidence: [EVIDENCE] })
				]
			}),
			card(2, 'new', { verified: false, not_shown: true, cover: null, chips: [chip(21, 'big_windows', 'not_shown')] })
		],
		weak: [card(3, null, { chips: [chip(31, 'big_windows', 'no')] })],
		favorite: [card(5, 'favorite', { decided_by: 'Owner', decided_at: '2026-11-14T11:00:00Z', research: { code: 'queued', text: 'Research queued', job_id: 9, not_before: null, report_ready: false } })],
		not_for_us: [card(6, 'not_for_us')]
	};
}

interface Calls {
	lists: string[];
	states: { body: unknown; csrf: string | null }[];
	wrong: { path: string; body: unknown; csrf: string | null }[];
	research: string[];
}

async function mockCandidates(ctx: BrowserContext): Promise<Calls> {
	const calls: Calls = { lists: [], states: [], wrong: [], research: [] };
	const data = fixture();
	type Item = ReturnType<typeof card>;
	await ctx.route(/\/api\/(candidates|findings|research-reports|agents|listings\/\d+\/(photo-keys|photos|research))/, async (route: Route) => {
		const req = route.request();
		const url = new URL(req.url());
		const path = url.pathname;
		const method = req.method();
		const json = (status: number, body: unknown) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
		const counts = { new: data.new.length, weak: data.weak.length, favorite: data.favorite.length, not_for_us: data.not_for_us.length };
		if (path === '/api/candidates/counts') return json(200, { counts });
		if (path === '/api/candidates' && method === 'GET') {
			const list = (url.searchParams.get('list') ?? 'new') as keyof typeof data;
			const filter = url.searchParams.get('filter') ?? 'all';
			calls.lists.push(`${list}:${filter}`);
			let items: Item[] = data[list];
			if (filter === 'verified') items = items.filter((i) => i.verified);
			if (filter === 'screen_only') items = items.filter((i) => !i.verified);
			if (filter === 'not_shown') items = items.filter((i) => i.not_shown);
			return json(200, { list, filter, items, next_cursor: null, counts, label: 'AI finding. Check the photo.' });
		}
		if (path === '/api/candidates/state' && method === 'POST') {
			const body = req.postDataJSON() as { listing_id: number; state: 'new' | 'favorite' | 'not_for_us' };
			calls.states.push({ body, csrf: req.headers()['x-csrf-token'] ?? null });
			for (const key of Object.keys(data) as (keyof typeof data)[]) {
				const i = data[key].findIndex((c) => c.listing.id === body.listing_id);
				if (i < 0) continue;
				const [moved] = data[key].splice(i, 1);
				data[body.state].push({ ...moved, state: body.state, candidate_id: moved.candidate_id ?? 300, result: null });
				break;
			}
			return json(200, { candidate: { candidate_id: 101, state: body.state, created: false }, job: body.state === 'favorite' ? { job_id: 9, created: true } : null, research: null });
		}
		if (/^\/api\/findings\/\d+\/feedback$/.test(path) || /^\/api\/research-reports\/\d+\/feedback$/.test(path)) {
			const body = req.postDataJSON() as { wrong: boolean };
			calls.wrong.push({ path, body, csrf: req.headers()['x-csrf-token'] ?? null });
			return json(200, { my_feedback: body.wrong ? 'wrong' : null, feedback_id: body.wrong ? 1 : null });
		}
		if (/^\/api\/listings\/\d+\/photo-keys$/.test(path))
			return json(200, { listing_id: 1, keys: { k_a: { seq: 2, status: 'ok' }, k_b: { seq: 0, status: 'ok' }, k_gone: { seq: null, status: 'removed' } } });
		if (/^\/api\/listings\/\d+\/photos$/.test(path))
			return json(200, {
				listing_id: 1,
				filter: { passes: true, reason: null, message: null },
				proxy_ready: true,
				photos: [0, 1, 2].map((seq) => ({ seq, medium: `${PROXY}/r/m/photo/48/a_${seq}.jpg?e=1&s=x`, large: `${PROXY}/r/l/photo/48/a_${seq}.jpg?e=1&s=x` }))
			});
		if (/^\/api\/listings\/\d+\/research$/.test(path)) {
			calls.research.push(`${method} ${path}${url.search}`);
			if (method === 'POST') return json(200, { job: { job_id: 12, created: true }, status: { code: 'queued', text: 'Research queued', job_id: 12, not_before: null, report_ready: true } });
			return json(200, RESEARCH);
		}
		if (path === '/api/agents/status') return json(200, AGENTS);
		return route.fallback();
	});
	await ctx.route(`${PROXY}/**`, (route) => route.fulfill({ status: 200, contentType: 'image/png', body: PNG }));
	return calls;
}

function item(key: string, type: string, text: string, extra: Record<string, unknown> = {}) {
	return { key, type, text, photos: [], refs: [], source: null, my_feedback: null, wrong_count: 0, ...extra };
}

const SECTIONS: [string, string, unknown[]][] = [
	['summary', 'Summary', [item('s1', 'text', 'Good light in the main rooms. <b>bold</b>')]],
	['photos', 'What the photos show', [item('p1', 'photo', 'A stain shows on the ceiling.', { photos: [{ photo_key: 'k_a', status: 'ok', seq: 2 }, { photo_key: 'k_gone', status: 'removed', seq: null }] })]],
	['listing_text', 'What the listing text says and does not say', []],
	['street', 'Street and surroundings', [item('i1', 'interpretation', 'The lot is low.', { refs: [{ key: 'flood.zone', panel: 'flood', label: 'Flood' }] })]],
	[
		'news',
		'News and planned changes',
		[
			item('n1', 'web', 'The city plans a road change.', { source: { url: 'https://www.slc.gov/planning/agenda-1', host: 'www.slc.gov', accessed: '2026-11-15', link: true, unverified: false } }),
			item('n2', 'web', 'A blog names a new store.', { source: { url: 'https://blog.example.org/store', host: 'blog.example.org', accessed: '2026-11-15', link: false, unverified: true } }),
			// A wrong server answer: a portal URL with the link flag. The page must not make a link.
			item('n3', 'web', 'A portal page.', { source: { url: PORTAL_PAGE, host: 'www.redfin.com', accessed: '2026-11-15', link: true, unverified: false } })
		]
	],
	['hoa', 'HOA', []],
	['schools', 'Schools: changes only', []],
	['noise', 'Noise and nuisance', []],
	['questions', 'Questions for the agent, the showing and the inspection', [item('q1', 'question', 'Ask the roof age.')]],
	['gaps', 'What the agent could not check', [item('g1', 'gap', 'No basement photo.')]],
	['sources', 'Sources', []]
];

const RESEARCH = {
	listing_id: 1,
	label: 'AI research. Check each item before you act.',
	status: { code: 'ready', text: 'Research ready', job_id: 8, not_before: null, report_ready: true },
	agents_paused: false,
	versions: [
		{ report_id: 31, created_at: '2026-11-15T10:00:00Z', model: 'claude-opus-5-5' },
		{ report_id: 30, created_at: '2026-11-10T10:00:00Z', model: 'claude-opus-5-5' }
	],
	report: {
		report_id: 31,
		job_id: 8,
		created_at: '2026-11-15T10:00:00Z',
		model: 'claude-opus-5-5',
		photo_set: 'set-aaaaaaaa',
		word_count: 40,
		source_count: 3,
		sections: SECTIONS.map(([section, title, items]) => ({ section, title, items }))
	}
};

const AGENTS = {
	agents_paused: true,
	candidates_paused: false,
	plan: 'max',
	queue: { pool: 12, claimed: 0, expired: 3 },
	research_week: { used: 2, limit: 10 },
	open_jobs: [{ job_id: 9, kind: 'favorite_research', state: 'queued', origin: 'favorite', listing_id: 5, address: '5 Test St', not_before: '2026-11-15T10:10:00Z', created_at: '2026-11-15T10:00:00Z' }],
	last_runs: [
		{ run_id: 4, task: 'candidates', job_id: 3, started_at: '2026-11-15T05:30:00Z', finished_at: '2026-11-15T06:00:00Z', outcome: 'partial', items_claimed: 15, items_done: 12, agent_note: 'Two listings had no photos. <script>x</script>', session_url: 'https://claude.ai/code/session_abc', session_link: true },
		{ run_id: 5, task: 'favorite', job_id: 8, started_at: '2026-11-15T07:00:00Z', finished_at: '2026-11-15T07:20:00Z', outcome: 'ok', items_claimed: 1, items_done: 1, agent_note: null, session_url: 'https://evil.example/session', session_link: false }
	],
	criteria: [
		{ criterion_id: 11, saved_search_id: 4, label: 'Big windows', importance: 'must', live: true, findings: 8, wrong: 2, wrong_share: 0.25 },
		{ criterion_id: 12, saved_search_id: 4, label: 'Mountain view', importance: 'nice', live: true, findings: 0, wrong: 0, wrong_share: null }
	]
};

async function setup(page: Page, context: BrowserContext, baseURL: string) {
	await recordCsp(page);
	await mockApi(context);
	const net = await guardNetwork(context, baseURL, 'mock');
	const calls = await mockCandidates(context);
	return { net, calls };
}

async function expectNoPortal(page: Page, net: { hosts: Set<string>; external: string[] }) {
	const refs = await page.evaluate((rx) => {
		const re = new RegExp(rx);
		return [...document.querySelectorAll('img, link, script, iframe, source, video, audio, object, embed, a')]
			.map((el) => el.getAttribute('src') ?? el.getAttribute('href') ?? el.getAttribute('data') ?? '')
			.filter((v) => re.test(v));
	}, PORTAL_HOSTS.source);
	expect(refs).toEqual([]);
	expect(net.external.filter((u) => PORTAL_HOSTS.test(u))).toEqual([]);
	expect([...net.hosts].filter((h) => PORTAL_HOSTS.test(h))).toEqual([]);
	expect(net.external).toEqual([]);
	expect(await cspViolations(page)).toEqual([]);
}

function cards(page: Page) {
	return page.getByTestId('candidate-card');
}

async function shown(page: Page): Promise<string[]> {
	return cards(page).evaluateAll((els) => els.map((e) => e.getAttribute('data-listing') ?? ''));
}

test('candidate inbox: lists, filters, chip colors, fixed label and no HTML from a value', async ({ page, context, baseURL }) => {
	const { net, calls } = await setup(page, context, baseURL!);
	await page.goto('/feed/candidates');
	await expect(cards(page)).toHaveCount(2);
	expect(await shown(page)).toEqual(['1', '2']);
	await expect(page.getByTestId('list-new')).toHaveText('New (2)');

	// Each card shows the fixed label.
	await expect(page.getByTestId('card-label')).toHaveText(['AI finding. Check the photo.', 'AI finding. Check the photo.']);

	// The four chip colors: green yes, amber unclear, grey not shown, red no.
	const first = cards(page).first();
	const chips = first.getByTestId('chip');
	await expect(chips).toHaveCount(4);
	const seen = await chips.evaluateAll((els) => els.map((e) => [e.getAttribute('data-verdict'), getComputedStyle(e).backgroundColor]));
	expect(Object.fromEntries(seen)).toEqual(COLORS);
	// A gone photo shows "photo removed" on the chip.
	await expect(chips.nth(1)).toContainText('photo removed');
	// A label with markup shows as text.
	await expect(chips.nth(3)).toContainText('<img src=x onerror=alert(1)> view');
	expect(await first.locator('.chips img').count()).toBe(0);

	// The cover comes from the signed proxy. Card 2 has no cover and the tags "Screen only" and "Not shown".
	await expect(first.locator('img.cover')).toHaveAttribute('src', /^https:\/\/img\.scoutguide\.net\/r\/m\/photo\//);
	await expect(first.locator('img.cover')).toHaveAttribute('referrerpolicy', 'no-referrer');
	await expect(first.locator('img.cover')).toHaveAttribute('loading', 'lazy');
	const second = cards(page).nth(1);
	await expect(second.getByTestId('tag-screen-only')).toBeVisible();
	await expect(second.getByTestId('tag-not-shown')).toBeVisible();
	await expect(first.getByTestId('tag-screen-only')).toHaveCount(0);

	// The filters of the list New.
	await page.getByTestId('filter-verified').click();
	await expect(cards(page)).toHaveCount(1);
	expect(await shown(page)).toEqual(['1']);
	await page.getByTestId('filter-screen_only').click();
	await expect.poll(() => shown(page)).toEqual(['2']);
	await page.getByTestId('filter-not_shown').click();
	await expect.poll(() => shown(page)).toEqual(['2']);
	await page.getByTestId('filter-all').click();
	await expect(cards(page)).toHaveCount(2);

	// The other lists.
	await page.getByTestId('list-weak').click();
	await expect.poll(() => shown(page)).toEqual(['3']);
	await expect(cards(page).first().getByTestId('tag-weak')).toHaveText('Weak match');
	await expect(cards(page).first().getByTestId('btn-favorite')).toBeVisible();
	await expect(cards(page).first().getByTestId('btn-not-for-us')).toHaveCount(0);
	await expect(page.getByTestId('filter-all')).toHaveCount(0);
	await page.getByTestId('list-favorite').click();
	await expect.poll(() => shown(page)).toEqual(['5']);
	await expect(cards(page).first().getByTestId('research-status')).toHaveText('Research queued');
	await page.getByTestId('list-not_for_us').click();
	await expect.poll(() => shown(page)).toEqual(['6']);
	expect(calls.lists).toEqual(expect.arrayContaining(['new:all', 'new:verified', 'new:screen_only', 'new:not_shown', 'weak:all', 'favorite:all', 'not_for_us:all']));

	await expectNoPortal(page, net);
	await noHorizontalScroll(page);
});

test('a chip opens the gallery at the photo_key after a reorder, and a gone photo shows "photo removed"', async ({ page, context, baseURL }) => {
	const { net } = await setup(page, context, baseURL!);
	await page.goto('/feed/candidates');
	const chips = cards(page).first().getByTestId('chip');
	await chips.nth(0).click();
	const viewer = page.getByTestId('evidence-viewer');
	const photo = viewer.getByTestId('evidence-photo');
	// The photo is at position 2 now, not at position 0 of the review.
	await expect(photo).toHaveAttribute('data-seq', '2');
	await expect(photo).toHaveAttribute('data-photo-key', 'k_a');
	await expect(photo).toHaveAttribute('src', `${PROXY}/r/m/photo/48/a_2.jpg?e=1&s=x`);
	await expect(photo).toHaveAttribute('referrerpolicy', 'no-referrer');
	await expect(photo).toHaveAttribute('loading', 'lazy');
	// The caption: reason, confidence, model and date. The region has the label "approximate".
	const caption = viewer.getByTestId('evidence-caption');
	await expect(caption).toContainText('Reason for big_windows.');
	await expect(caption).toContainText('high');
	await expect(caption).toContainText('claude-opus-5-5');
	await expect(caption).toContainText('Nov 14, 2026');
	await expect(viewer.getByTestId('evidence-box')).toContainText('approximate');
	await expect(viewer.getByTestId('evidence-region')).toHaveText('Region (approximate): left half');
	await viewer.getByRole('button', { name: 'Close' }).click();
	await expect(viewer).toHaveCount(0);

	// The gone photo: "photo removed", and the reason stays.
	await chips.nth(1).click();
	await expect(viewer.getByTestId('evidence-removed')).toHaveText('photo removed');
	await expect(viewer.getByTestId('evidence-photo')).toHaveCount(0);
	await expect(viewer.getByTestId('evidence-caption')).toContainText('Reason for mountain_view.');
	await page.keyboard.press('Escape');
	await expect(viewer).toHaveCount(0);

	// A finding with no evidence photo.
	await chips.nth(2).click();
	await expect(viewer.getByTestId('evidence-none')).toBeVisible();
	await page.keyboard.press('Escape');

	await expectNoPortal(page, net);
	await noHorizontalScroll(page);
});

test('"Favorite" and "Not for us" send the decision, and "Wrong" sends feedback', async ({ page, context, baseURL }) => {
	const { calls } = await setup(page, context, baseURL!);
	await page.goto('/feed/candidates');
	await expect(cards(page)).toHaveCount(2);

	// "Wrong" toggle on a chip.
	const wrong = cards(page).first().getByTestId('chip-wrong').first();
	await expect(wrong).toHaveAttribute('aria-pressed', 'false');
	await wrong.click();
	await expect(wrong).toHaveAttribute('aria-pressed', 'true');
	await wrong.click();
	await expect(wrong).toHaveAttribute('aria-pressed', 'false');
	expect(calls.wrong.map((w) => [w.path, w.body])).toEqual([
		['/api/findings/11/feedback', { wrong: true }],
		['/api/findings/11/feedback', { wrong: false }]
	]);

	// "Favorite" on card 1. The card moves to the list Favorite.
	await cards(page).first().getByTestId('btn-favorite').click();
	await expect.poll(() => shown(page)).toEqual(['2']);
	await expect(page.getByTestId('list-favorite')).toHaveText('Favorite (2)');
	// "Not for us" on card 2.
	await cards(page).first().getByTestId('btn-not-for-us').click();
	await expect(page.getByTestId('inbox-empty')).toBeVisible();
	// "Favorite" on a weak match.
	await page.getByTestId('list-weak').click();
	await cards(page).first().getByTestId('btn-favorite').click();
	await expect(page.getByTestId('inbox-empty')).toBeVisible();
	expect(calls.states.map((s) => s.body)).toEqual([
		{ listing_id: 1, saved_search_id: 4, state: 'favorite' },
		{ listing_id: 2, saved_search_id: 4, state: 'not_for_us' },
		{ listing_id: 3, saved_search_id: 4, state: 'favorite' }
	]);
	expect(calls.states.every((s) => s.csrf !== null)).toBe(true);
	expect(calls.wrong.every((s) => s.csrf !== null)).toBe(true);

	// A decided card can go back to New.
	await page.getByTestId('list-not_for_us').click();
	await expect.poll(() => shown(page)).toEqual(['6', '2']);
	await cards(page).first().getByTestId('btn-new').click();
	await expect.poll(() => shown(page)).toEqual(['2']);
	expect(calls.states.at(-1)?.body).toEqual({ listing_id: 6, saved_search_id: 4, state: 'new' });
});

test('Feed shows the Candidates tab with a count badge', async ({ page, context, baseURL }) => {
	await setup(page, context, baseURL!);
	await page.goto('/feed');
	await expect(page.getByTestId('candidates-badge')).toHaveText('2');
	await page.getByRole('tab', { name: /Candidates/ }).click();
	await expect(cards(page)).toHaveCount(2);
});

test('research tab: sections, refs to panels, allowlisted link, unverified source as plain text', async ({ page, context, baseURL }) => {
	const { net, calls } = await setup(page, context, baseURL!);
	await page.goto('/l/1?tab=research');
	const panel = page.getByTestId('listing-panel');
	const tab = panel.getByTestId('research-tab');
	await expect(tab.getByTestId('research-label')).toHaveText('AI research. Check each item before you act.');
	await expect(tab.getByTestId('research-tab-status')).toHaveText('Research ready');
	await expect(panel.getByTestId('research-status')).toContainText('Research ready');
	await expect(tab).toContainText('claude-opus-5-5');
	await expect(tab).toContainText('Nov 15, 2026');

	// Each section shows in the fixed order. An empty section shows "Nothing found".
	await expect(tab.locator('h3')).toHaveText(SECTIONS.map((s) => s[1]));
	for (const name of ['listing_text', 'hoa', 'schools', 'noise', 'sources']) await expect(tab.getByTestId(`section-${name}`)).toContainText('Nothing found');
	// Text with markup shows as text.
	await expect(tab.getByTestId('section-summary')).toContainText('<b>bold</b>');

	// A photo item shows its thumbnail by photo_key. A gone photo shows "photo removed".
	const photos = tab.getByTestId('section-photos');
	await expect(photos.locator('img')).toHaveAttribute('src', `${PROXY}/r/m/photo/48/a_2.jpg?e=1&s=x`);
	await expect(photos.locator('img')).toHaveAttribute('referrerpolicy', 'no-referrer');
	await expect(photos).toContainText('photo removed');

	// An allowlisted source is a link with rel="noopener noreferrer".
	const link = tab.getByTestId('source-link');
	await expect(link).toHaveCount(1);
	await expect(link).toHaveAttribute('href', 'https://www.slc.gov/planning/agenda-1');
	await expect(link).toHaveAttribute('rel', 'noopener noreferrer');
	await expect(link).toHaveAttribute('target', '_blank');
	await expect(link).toContainText('www.slc.gov');
	// An unverified source is plain text with its label. It has no link.
	const plain = tab.getByTestId('source-plain');
	await expect(plain).toHaveCount(2);
	await expect(plain.first()).toContainText('Unverified source');
	await expect(plain.first()).toContainText('blog.example.org');
	await expect(plain.first()).toContainText('https://blog.example.org/store');
	expect(await plain.locator('a').count()).toBe(0);
	expect(await tab.locator('a').count()).toBe(1);

	// "Wrong" on a report item.
	const wrong = tab.locator('[data-key="n2"]').getByTestId('item-wrong');
	await wrong.click();
	await expect(wrong).toHaveAttribute('aria-pressed', 'true');
	expect(calls.wrong.map((w) => [w.path, w.body])).toEqual([['/api/research-reports/31/feedback', { wrong: true, item_key: 'n2' }]]);

	// The version list and "Research again".
	await tab.getByTestId('research-versions').selectOption('30');
	await expect.poll(() => calls.research).toContain('GET /api/listings/1/research?report_id=30');
	await tab.getByTestId('research-again').click();
	await expect.poll(() => calls.research).toContain('POST /api/listings/1/research');

	await expectNoPortal(page, net);

	// A refs key is a link to its panel. It opens the Details tab.
	const ref = tab.getByTestId('ref-link');
	await expect(ref).toHaveText('Flood');
	await expect(ref).toHaveAttribute('data-panel', 'flood');
	await ref.click();
	await expect(panel.getByTestId('research-tab')).toHaveCount(0);
	await expect(panel.locator('[data-panel="facts"]')).toBeVisible();
	await panel.getByTestId('tab-research').click();
	await expect(panel.getByTestId('research-tab')).toBeVisible();
	await noHorizontalScroll(page);
});

test('Settings > AI agents: queue, expired count, last run, session link and the wrong share', async ({ page, context, baseURL }) => {
	const { net } = await setup(page, context, baseURL!);
	await page.goto('/settings/agents');
	await expect(page.getByTestId('agents-paused')).toBeVisible();
	await expect(page.getByTestId('queue-pool')).toHaveText('12');
	await expect(page.getByTestId('queue-expired')).toHaveText('3');
	const runs = page.getByTestId('agent-run');
	await expect(runs).toHaveCount(2);
	await expect(runs.first().getByTestId('run-outcome')).toHaveText('Partial');
	await expect(runs.first()).toContainText('12 of 15 items');
	await expect(runs.first()).toContainText('<script>x</script>');
	const link = runs.first().getByTestId('session-link');
	await expect(link).toHaveAttribute('href', 'https://claude.ai/code/session_abc');
	await expect(link).toHaveAttribute('rel', 'noopener noreferrer');
	// A session URL on another host shows as plain text.
	await expect(runs.nth(1).getByTestId('session-link')).toHaveCount(0);
	await expect(runs.nth(1).getByTestId('session-plain')).toHaveText('https://evil.example/session');
	const rows = page.getByTestId('criterion-row');
	await expect(rows.first()).toContainText('25%');
	await expect(rows.nth(1)).toContainText('no finding');
	await expectNoPortal(page, net);
	await noHorizontalScroll(page);
});
