// AG-2 checks of Settings > Candidate search: criteria cards, add form, version check, history with undo,
// "Test this criterion", and plain text for each value. The tests answer each API request.
import { expect, test, type Route } from '@playwright/test';
import { cspViolations, guardNetwork, mockApi, noHorizontalScroll, recordCsp } from './helpers';

const CRITERION = {
	id: 11,
	saved_search_id: 4,
	key: 'living_room_large_windows',
	label: 'Big living-room windows <img src=x>',
	definition: 'The main living room has windows that cover about half of one wall or more.',
	importance: 'must',
	weight: 4,
	where_visible: 'interior',
	not_evidence: 'Bonus rooms.',
	keywords: ['wall of windows'],
	photo_tags: ['Living'],
	active: true,
	sort: 100,
	live: true,
	hidden_at: null
};

function detail(version: number) {
	return {
		saved_search_id: 4,
		name: null,
		criteria_version: version,
		live_count: 1,
		max_active: 8,
		criteria: [CRITERION],
		history: [
			{
				change_set_id: 21,
				at: '2026-11-14T10:00:00Z',
				actor: 'ai:2:claude',
				actor_label: 'Claude for Wife',
				origin: 'ui',
				ai: true,
				undone_at: null,
				undone_by_label: null,
				can_undo: true,
				changes: [{ criterion_id: 11, action: 'update', field: 'weight', old_value: 3, new_value: 4 }]
			}
		]
	};
}

test.beforeEach(async ({ page }) => {
	await recordCsp(page);
});

test('candidate search: cards, add, history undo and the criterion test', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	const posts: { path: string; body: unknown }[] = [];
	let version = 3;
	await context.route(/\/api\/(criteria|changes)/, async (route: Route) => {
		const url = new URL(route.request().url());
		const method = route.request().method();
		const json = (status: number, body: unknown) =>
			route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
		if (method === 'POST') {
			posts.push({ path: url.pathname, body: route.request().postDataJSON() });
			version += 1;
			return json(200, { criterion_id: 12, criteria_version: version, change_set_id: 30, changed: [], created: true });
		}
		if (url.pathname === '/api/criteria')
			return json(200, {
				searches: [{ saved_search_id: 4, name: null, criteria_version: version, live_count: 1, total_count: 1, ai_screen: true }],
				limits: { max_active: 8, max_searches: 3 }
			});
		if (url.pathname === '/api/criteria/4') return json(200, detail(version));
		if (url.pathname === '/api/criteria/4/11/recent')
			return json(200, {
				criterion_id: 11,
				label: CRITERION.label,
				verdicts: [
					{
						listing_id: 5,
						stage: 'screen',
						verdict: 'yes',
						confidence: 'high',
						reason: 'Wall of windows <b>in</b> photo 3.',
						created_at: '2026-11-14T09:00:00Z',
						address_line: '5 Test St',
						city: 'Lehi'
					}
				]
			});
		return json(404, { detail: 'No mock for this path.' });
	});

	await page.goto('/settings');
	await page.getByRole('link', { name: 'Edit the photo criteria' }).click();
	await expect(page).toHaveURL(/\/settings\/candidates$/);
	await expect(page.getByRole('heading', { name: 'Candidate search' })).toBeVisible();
	await expect(page.getByTestId('criteria-version')).toHaveText('Version 3');
	// A value shows as text. The label makes no image.
	await expect(page.getByTestId('criteria').getByText('Big living-room windows <img src=x>', { exact: true })).toBeVisible();
	expect(await page.locator('main img').count()).toBe(0);
	await expect(page.getByText('AI changed')).toBeVisible();

	// Test this criterion: the reason is plain text.
	await page.getByRole('button', { name: 'Test this criterion' }).click();
	await expect(page.getByTestId('criterion-test')).toContainText('Wall of windows <b>in</b> photo 3.');
	expect(await page.locator('[data-testid="criterion-test"] b').count()).toBe(0);

	// Add a criterion. The request carries the version that the page shows.
	await page.getByRole('button', { name: 'Add a criterion' }).click();
	await page.getByLabel(/^Label/).fill('Finished basement');
	await page.getByLabel(/^Definition/).click();
	await expect(page.getByLabel(/^Key/)).toHaveValue('finished_basement');
	await page.getByLabel(/^Definition/).fill('The basement has finished walls and floors.');
	await page.getByLabel(/^Words/).fill('finished basement, rec room');
	await page.getByRole('button', { name: 'Save', exact: true }).click();
	await expect(page.getByRole('status')).toContainText('version is now 4');
	expect(posts[0].path).toBe('/api/criteria/4');
	expect(posts[0].body).toMatchObject({
		expected_version: 3,
		criterion: { key: 'finished_basement', keywords: ['finished basement', 'rec room'], importance: 'nice', weight: 3 }
	});

	// Undo in the history uses the change set undo of the app.
	await page.getByRole('button', { name: 'Undo' }).click();
	await expect.poll(() => posts.map((p) => p.path)).toContain('/api/changes/21/undo');

	await noHorizontalScroll(page);
	expect(await cspViolations(page)).toEqual([]);
});
