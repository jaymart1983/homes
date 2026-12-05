// Mortgage profile page and the monthly cost section of the listing panel (owner, 2026-11-18).
// The tests answer each /api/ request in the browser. No request leaves the test computer.
import { expect, test, type BrowserContext } from '@playwright/test';
import { cspViolations, guardNetwork, mockApi, recordCsp, waitForMap } from './helpers';

const MARKET = { rate_pct: 6.5, source: 'pmms', label: 'Freddie Mac PMMS national average, 30-year fixed', as_of: '2026-11-12', stale: false, estimate: true };

const VIEW = {
	profile: null,
	offers: [],
	income_monthly: null,
	ratios: { dti: null, front_end: null, back_end: null },
	market: MARKET,
	market_basis: { loan_type: 'conventional', term_years: 30, ltv_pct: 80 },
	label: 'Estimate'
};

const LINES = { principal_interest: 2528.27, tax: 233.33, insurance: 100, hoa: 50, pmi: 0, total: 2911.6 };
const CASH = { down_payment: 100000, closing_costs: 15000, prepaids: 1900, points_cost: 0, credits: 0, total: 116900, short_usd: 0 };

const ESTIMATE = {
	label: 'Estimate',
	listing_id: 1,
	price: 500000,
	down_payment: 100000,
	down_pct: 20,
	loan_amount: 400000,
	base_loan: 400000,
	ltv_pct: 80,
	loan_type: 'conventional',
	rate_type: 'conventional',
	term_years: 30,
	tax: { annual: 2800, rate_pct: 0.56, source: 'county typical' },
	insurance: { annual: 1200, source: 'listing estimate' },
	hoa: { monthly: 50, known: true },
	pmi_rate_pct: 0,
	market: MARKET,
	note_rate_pct: 6.5,
	scenarios: [
		{ key: 'market', label: 'Market estimate', rate_pct: 6.5, monthly: LINES, source: 'pmms', as_of: '2026-11-12' },
		{ key: 'offer:3', label: 'Bonneville', rate_pct: 6.25, monthly: { ...LINES, principal_interest: 2462.87, total: 2846.2 }, points: 0.5, lock_expires: '2026-12-20', kind: 'fixed' },
		{ key: 'offer:4', label: 'Ivory Homes', rate_pct: 6.5, monthly: LINES, kind: 'relative_buydown', lock_expires: null, temporary: { steps: [2, 1], base_rate_pct: 6.5, years: [], explain: 'x', token: 'x', subsidy_usd: 0 } }
	],
	incentives: [
		{ id: 9, kind: 'relative_buydown', schedule: '2-1', steps: [2, 1], points: null, fees_usd: null, temporary: true, explain: null, token: null, rate_pct: null, credit_usd: null, conditions: 'With the preferred lender', lender: '', expires_on: null, source: 'photo', source_ref: 'photo 4', label: '2-1 temporary buydown', years: [], effective_rate_pct: null, monthly: null }
	],
	cash_to_close: CASH,
	notes: [],
	profile_set: true,
	basis: { price: 500000, tax_annual: 2800, insurance_annual: 1200, hoa_monthly: 50, loan_type: 'conventional', term_years: 30, pmi_steps: [[95, 0.7], [90, 0.51], [85, 0.38], [80, 0.23]], cash: 140000, down_pct_cap: 20, closing_cost_pct: 3, least_down_pct: 3, conforming_limit: 832750 },
	conforming: { limit: 832750, limit_year: 2026, status: 'conforming', headroom: 432750, extra_down: 0, spread_pct: 0.25, compare: null },
	conventional: { rate_pct: 6.5, rate_note: '6.5%, Freddie Mac PMMS', monthly: LINES, down_payment: 100000, down_pct: 20, loan_amount: 400000, ltv_pct: 80, cash_to_close: CASH, cash_plan: null, plan_inputs: { points: 0, credits: 0, fees: 0 } },
	incentive: { rate_pct: 4.5, rate_note: 'x', monthly: { ...LINES, principal_interest: 2026.74, total: 2410.07 }, down_payment: 100000, down_pct: 20, loan_amount: 400000, ltv_pct: 80, cash_to_close: CASH, cash_plan: null, plan_inputs: { points: 0, credits: 0, fees: 0 }, from: 'offer', kind: 'relative_buydown', label: 'Pennymac 2-1 buydown', source: 'lender offer, Pennymac', steps: [2, 1], years: [], explain: 'Temporary discounted rate: 2 points below the estimated market rate (6.5%) in year 1, 1 point below in year 2, then 6.5% from year 3. Source: lender offer, Pennymac.', temporary: true, long_rate_pct: 6.5, long_monthly: LINES, long_from: '3' },
	ratios: { dti: 7.5, front_end: 24.3, back_end: 31.8 },
	cash_available: 140000
};

function quotes(fetched: boolean, pinned: number | null) {
	const row = (id: number, source: string, product: string, rate: number, matched: boolean) => ({ id, source, product, loan_type: 'conventional', term_years: 30, rate_pct: rate, apr_pct: rate + 0.13, points: null, as_of: '2026-11-18', url: 'https://example.org/rates', assumptions: 'Credit 740', matched });
	const src = (key: string, label: string, rows: unknown[]) => ({ key, label, kind: 'lender', note: '', url: 'https://example.org', status: fetched ? { outcome: 'ok', note: '', fetched_at: '2026-11-18T12:00:00Z' } : null, rows: fetched ? rows : [] });
	return {
		query: { loan_type: 'conventional', term_years: 30, ltv_pct: 80, credit_band: 740 },
		sources: [src('macu', 'Mountain America CU (advertised)', [row(1, 'macu', '30-year fixed mortgage', 6.875, true)]), src('pennymac', 'Pennymac (current lender, advertised)', [row(2, 'pennymac', 'Conventional 30 Year Fixed', 7.0, true)]), { key: 'fred', label: 'Optimal Blue index (FRED)', kind: 'index', note: '', url: '', status: fetched ? { outcome: 'needs_key', note: '', fetched_at: '2026-11-18T12:00:00Z' } : null, rows: [] }],
		median_pct: fetched ? 6.938 : null,
		matched: fetched ? 2 : 0,
		pinned: pinned ? { quote_id: pinned, label: 'Mountain America CU 30-year fixed mortgage', rate_pct: 6.875, as_of: '2026-11-18' } : null,
		fetching: false
	};
}

async function mockMortgage(ctx: BrowserContext) {
	const calls = { puts: [] as unknown[], estimates: [] as string[], fetches: 0, pins: [] as unknown[] };
	let fetched = false;
	let pinned: number | null = null;
	await ctx.route(/\/api\/mortgage\//, async (route) => {
		const req = route.request();
		const url = new URL(req.url());
		const json = (status: number, body: unknown) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
		if (url.pathname === '/api/mortgage/profile' && req.method() === 'GET') return json(200, VIEW);
		if (url.pathname === '/api/mortgage/profile' && req.method() === 'PUT') {
			const body = req.postDataJSON() as { profile: Record<string, unknown>; offers: Record<string, unknown>[] };
			calls.puts.push(body);
			return json(200, { ...VIEW, profile: body.profile, offers: body.offers });
		}
		if (url.pathname === '/api/mortgage/rates') return json(200, quotes(fetched, pinned));
		if (url.pathname === '/api/mortgage/rates/fetch') {
			calls.fetches += 1;
			fetched = true;
			return json(200, { ...quotes(true, pinned), queued: true });
		}
		if (url.pathname === '/api/mortgage/rates/pin') {
			const body = req.postDataJSON() as { quote_id: number | null };
			calls.pins.push(body);
			pinned = body.quote_id;
			return json(200, quotes(fetched, pinned));
		}
		if (url.pathname === '/api/mortgage/listings/1') {
			calls.estimates.push(url.search);
			return json(200, ESTIMATE);
		}
		return json(404, { detail: 'No mock.' });
	});
	return calls;
}

test('Mortgage opens from the Profile popup, shows the DTI and the rate, and OK saves the profile with an offer', async ({ page, context, baseURL }) => {
	await recordCsp(page);
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	const calls = await mockMortgage(context);
	await page.goto('/');
	await page.getByTestId('profile-button').click();
	await page.getByRole('dialog', { name: 'Profile menu' }).getByRole('link', { name: 'Mortgage', exact: true }).click();
	await expect(page).toHaveURL(/\/mortgage$/);
	await expect(page.getByTestId('frame-title')).toHaveText('Mortgage');
	await expect(page.getByTestId('mortgage-market')).toContainText('6.5%');

	await page.getByLabel('Gross income').fill('180000');
	await page.getByLabel('Gross income').blur();
	await page.getByLabel('Credit score 1').fill('771');
	await page.getByLabel('Credit score 2').fill('744');
	await page.getByLabel('Monthly debts').fill('1500');
	await page.getByLabel('Monthly debts').blur();
	// 1,500 of 15,000 a month.
	await expect(page.getByTestId('mortgage-dti')).toContainText('10%');
	await page.getByLabel('Cash to close').fill('150000');
	await page.getByLabel('Cash to close').blur();
	await page.getByLabel('Type').selectOption('fha');
	await page.getByTestId('mortgage-add-offer').click();
	const offer = page.getByTestId('mortgage-offer');
	await offer.getByLabel('Lender', { exact: true }).fill('Bonneville');
	await offer.getByLabel('Rate %').fill('6.25');
	await offer.getByLabel('Lock expires').fill('2026-12-20');
	await page.getByTestId('mortgage-add-offer').click();
	const second = page.getByTestId('mortgage-offer').nth(1);
	await second.getByRole('radio', { name: 'Temporary buydown' }).click();
	await second.getByLabel('Lender or builder').fill('Ivory Homes');
	await second.getByLabel('Year 1 points off').fill('2');
	await second.getByLabel('Year 2 points off').fill('1');
	await page.getByTestId('frame-ok').click();
	await expect(page).toHaveURL(/\/$/);
	expect(calls.puts).toHaveLength(1);
	const body = calls.puts[0] as { profile: Record<string, unknown>; offers: Record<string, unknown>[] };
	expect(body.profile).toMatchObject({ income_amount: 180000, income_period: 'annual', borrower1_score: 771, borrower2_score: 744, monthly_debts: 1500, down_cash: 150000, down_pct: 20, loan_type: 'fha', term_years: 30 });
	expect(body.offers).toEqual([
		expect.objectContaining({ kind: 'fixed', lender: 'Bonneville', rate_pct: 6.25, lock_expires: '2026-12-20' }),
		expect.objectContaining({ kind: 'relative_buydown', lender: 'Ivory Homes', rate_pct: null, steps: [2, 1] })
	]);
	expect(await cspViolations(page)).toEqual([]);
});

test('a bad credit score keeps the page open with an error and saves nothing', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	const calls = await mockMortgage(context);
	await page.goto('/mortgage');
	await expect(page.getByTestId('mortgage-market')).toBeVisible();
	await page.getByLabel('Credit score 1').fill('900');
	await page.getByTestId('frame-ok').click();
	await expect(page.getByRole('alert')).toContainText('Credit score 1');
	await expect(page).toHaveURL(/\/mortgage$/);
	expect(calls.puts).toHaveLength(0);
});

test('listing panel: the mortgage lines under the price, and the Mortgage section with two columns and a cash tweak', async ({ page, context, baseURL }) => {
	await recordCsp(page);
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	const calls = await mockMortgage(context);
	await page.goto('/?listing=1');
	await waitForMap(page);
	const panel = page.getByTestId('listing-panel');
	// The two lines under the price: always visible, one estimate request.
	await expect(panel.getByTestId('mortgage-line')).toHaveText('Mortgage $2,912/mo');
	const incLine = panel.getByTestId('incentive-line');
	// Owner, 2026-11-18: one compact line. The years are in the tooltip of the temp marker.
	await expect(incLine).toHaveText(/^Incentive\s*\$2,410\s*temp\s*→ \$2,912\/mo$/);
	await incLine.getByTestId('temp-rate').focus();
	await expect(incLine.getByTestId('temp-rate-tip')).toContainText('2 points below the estimated market rate (6.5%)');
	await expect(incLine.getByTestId('temp-rate-tip')).toContainText('$2,410/mo in yr 1, then $2,912/mo from yr 3');
	// Each line is one line high at the narrowest pane.
	for (const id of ['mortgage-line', 'incentive-line']) {
		const h = (await panel.getByTestId(id).boundingBox())!.height;
		expect(h).toBeLessThan(26);
	}

	// The section under the photos: collapsed, then two columns.
	const section = panel.getByTestId('mortgage-section');
	await expect(section.getByTestId('mortgage-toggle')).toContainText('Mortgage');
	await expect(section.getByTestId('mortgage-table')).toHaveCount(0);
	await section.getByTestId('mortgage-toggle').click();
	await expect(section.getByTestId('mortgage-col-conventional')).toContainText('Conventional');
	await expect(section.getByTestId('mortgage-col-incentive')).toContainText('+ incentive');
	await expect(section.getByTestId('mortgage-total-conventional')).toContainText('$2,912');
	await expect(section.getByTestId('mortgage-total-incentive')).toContainText('$2,410');
	await expect(section.getByTestId('mortgage-long-incentive')).toContainText('→ $2,912 from yr 3');
	await expect(section.getByTestId('mortgage-cash-conventional')).toContainText('$116,900');
	await expect(section.getByTestId('mortgage-src-tax')).toHaveText('(county typical)');
	await expect(section.getByTestId('mortgage-years')).toContainText('Yr 3+ 6.5%: $2,912');
	// A loan of 400,000 is conforming: the badge and the 2026 limit, no jumbo compare.
	await expect(section.getByTestId('mortgage-limit')).toContainText(/Conforming\s*Limit \$832,750 \(2026\)/);
	await expect(section.getByTestId('mortgage-jumbo-badge')).toHaveCount(0);

	// The cash to close is all in: less cash gives a smaller down payment and PMI.
	await section.getByTestId('mortgage-cash-input').fill('60000');
	await expect(section.getByTestId('mortgage-cash-conventional')).toContainText('$60,000');
	await expect(section.getByTestId('mortgage-total-conventional')).not.toContainText('$2,912');
	await section.getByRole('button', { name: 'Reset' }).click();
	await expect(section.getByTestId('mortgage-total-conventional')).toContainText('$2,912');
	expect(calls.estimates).toEqual(['']);
	expect(calls.puts).toHaveLength(0);
	expect(await cspViolations(page)).toEqual([]);
});

test('Get rates fills the table from the public sources, and a pin makes one row our market rate', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await guardNetwork(context, baseURL!, 'mock');
	const calls = await mockMortgage(context);
	await page.goto('/mortgage');
	const table = page.getByTestId('rates-table');
	await expect(table.getByTestId('rate-row-macu')).toContainText('not fetched yet');
	await table.getByTestId('get-rates').click();
	await expect(table.getByTestId('rate-row-macu')).toContainText('6.875%');
	await expect(table.getByTestId('rate-row-fred')).toContainText('needs a FRED API key');
	await expect(table.getByTestId('pennymac-quote')).toContainText('enter your quote');
	await expect(page.getByTestId('rates-median')).toContainText('6.938%');
	await table.getByTestId('rate-row-macu').getByTestId('pin-rate').click();
	await expect(page.getByTestId('rates-median')).toContainText('Pinned: 6.875%');
	expect(calls.fetches).toBe(1);
	expect(calls.pins).toEqual([{ quote_id: 1 }]);
});
