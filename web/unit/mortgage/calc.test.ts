// Unit tests of the web mortgage calculator. The numbers match scout/tests/core/test_mortgage_unit.py.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { buydownYears, cashPlan, dollars, downFromCash, explainRelative, jumboCompare, loanForDown, prepaids, relativeYears, taxRatePct, insurancePct, lines, loanFor, monthlyIncome, monthlyPi, parseNumber, pct, ratio, type Basis } from '../../src/lib/mortgage/calc.ts';

const BASIS: Basis = {
	price: 500_000,
	tax_annual: 2_800,
	insurance_annual: 1_200,
	hoa_monthly: 50,
	loan_type: 'conventional',
	term_years: 30,
	pmi_steps: [
		[95, 0.7],
		[90, 0.51],
		[85, 0.38],
		[80, 0.23]
	]
};

describe('monthlyPi', () => {
	it('matches the server values', () => {
		assert.equal(Math.round(monthlyPi(400_000, 6.5, 30) * 100) / 100, 2528.27);
		assert.equal(Math.round(monthlyPi(300_000, 6, 15) * 100) / 100, 2531.57);
		assert.equal(monthlyPi(360_000, 0, 30), 1000);
		assert.equal(monthlyPi(0, 6.5, 30), 0);
	});
});

describe('lines', () => {
	it('gives the five lines and the total at 20 % down', () => {
		const loan = loanFor(BASIS, 20);
		assert.deepEqual(loan, { down_payment: 100_000, down_pct: 20, base_loan: 400_000, loan_amount: 400_000, ltv_pct: 80 });
		assert.deepEqual(lines(BASIS, loan, 6.5), { principal_interest: 2528.27, tax: 233.33, insurance: 100, hoa: 50, pmi: 0, total: 2911.6 });
	});

	it('adds PMI above 80 % LTV', () => {
		const loan = loanFor(BASIS, 10);
		assert.equal(loan.loan_amount, 450_000);
		assert.equal(lines(BASIS, loan, 7).pmi, Math.round(((450_000 * 0.38) / 100 / 12) * 100) / 100);
		assert.equal(insurancePct(BASIS.pmi_steps, 96.5), 0.7);
		assert.equal(insurancePct(BASIS.pmi_steps, 80), 0);
	});

	it('adds the FHA and VA upfront fees to the loan', () => {
		const fha = loanFor({ ...BASIS, loan_type: 'fha' }, 3.5);
		assert.equal(fha.base_loan, 482_500);
		assert.equal(fha.loan_amount, Math.round(482_500 * 1.0175 * 100) / 100);
		const va = loanFor({ ...BASIS, loan_type: 'va', pmi_steps: [] }, 0);
		assert.equal(va.loan_amount, 510_750);
		assert.equal(lines({ ...BASIS, loan_type: 'va', pmi_steps: [] }, va, 6).pmi, 0);
	});

	it('clamps the down payment', () => {
		assert.equal(loanFor(BASIS, 140).base_loan, 0);
		assert.equal(loanFor(BASIS, -5).down_payment, 0);
	});
});

describe('buydownYears', () => {
	it('gives each buydown year and then the note rate', () => {
		assert.deepEqual(buydownYears(6.5, '2-1'), [
			{ year: '1', rate: 4.5 },
			{ year: '2', rate: 5.5 },
			{ year: '3+', rate: 6.5 }
		]);
		assert.deepEqual(buydownYears(6.5, '1-0'), [
			{ year: '1', rate: 5.5 },
			{ year: '2+', rate: 6.5 }
		]);
		assert.equal(buydownYears(7, '3-2-1').length, 4);
		assert.deepEqual(buydownYears(6.5, '2:1'), []);
	});
});

describe('helpers', () => {
	it('parses numbers and ratios', () => {
		assert.equal(parseNumber('12.5%', 0, 100), 12.5);
		assert.equal(parseNumber('$150,000', 0, 1e9), 150_000);
		assert.equal(parseNumber('', 0, 100), null);
		assert.equal(parseNumber('120', 0, 100), null);
		assert.equal(parseNumber('abc', 0, 100), null);
		assert.equal(ratio(1500, 10_000), 15);
		assert.equal(ratio(1500, null), null);
		assert.equal(monthlyIncome(120_000, 'annual'), 10_000);
		assert.equal(monthlyIncome(9_000, 'monthly'), 9_000);
		assert.equal(dollars(2911.6), '$2,912');
		assert.equal(dollars(null), '–');
		assert.equal(pct(6.125), '6.125%');
	});
});

describe('relative buydowns and tax rates', () => {
	it('gives the years below the base and the server explanation', () => {
		assert.deepEqual(relativeYears(6.4, [2, 1]), [
			{ year: '1', rate: 4.4 },
			{ year: '2', rate: 5.4 },
			{ year: '3+', rate: 6.4 }
		]);
		assert.deepEqual(relativeYears(6.4, [1, 0]), [
			{ year: '1', rate: 5.4 },
			{ year: '2+', rate: 6.4 }
		]);
		assert.equal(
			explainRelative(6.4, [2, 1], 'lender offer, Ivory Homes'),
			'Temporary discounted rate: 2 points below the estimated market rate (6.4%) in year 1, 1 point below in year 2, then 6.4% from year 3. Source: lender offer, Ivory Homes.'
		);
	});

	it('keeps only a plausible listing tax rate in percent', () => {
		assert.equal(taxRatePct(0.48), 0.48);
		assert.equal(taxRatePct('1.11'), 1.11);
		assert.equal(taxRatePct(0.0002), null);
		assert.equal(taxRatePct(4), null);
		assert.equal(taxRatePct(null), null);
	});
});

describe('cash to close (all in)', () => {
	const B = { ...BASIS, closing_cost_pct: 3, least_down_pct: 3 };

	it('gives the down payment after the costs, the same as cash_plan() of the server', () => {
		assert.equal(prepaids(2800, 1200), 1900);
		assert.equal(cashPlan(60_000, B).down_payment, 43_100);
		const plan = cashPlan(60_000, B, { points: 1, credits: 2000, fees: 0 });
		assert.equal(plan.down_payment, Math.round((40_100 / 0.99) * 100) / 100);
		const total = plan.down_payment + plan.closing_costs + plan.prepaids + plan.points_cost - plan.credits;
		assert.ok(Math.abs(total - 60_000) < 0.02);
	});

	it('floors at the least down payment and says what is short', () => {
		const plan = cashPlan(25_000, B);
		assert.equal(plan.down_payment, 15_000);
		assert.equal(plan.short_usd, 15_000 - (25_000 - 16_900));
		assert.equal(downFromCash(150_000, { ...B, down_pct_cap: 20 }).down, 100_000);
		assert.equal(loanForDown(B, 43_100).loan_amount, 456_900);
	});
});

describe('jumbo vs conforming', () => {
	const B = { ...BASIS, price: 1_100_000 };

	it('gives the conforming loan at the limit with the extra down payment, the same as conforming_view() of the server', () => {
		const c = jumboCompare(B, 110_000, 6.75, 832_750, 0.25)!;
		assert.equal(c.jumbo.loan.loan_amount, 990_000);
		assert.equal(c.conforming.down, 267_250);
		assert.equal(c.conforming.loan.loan_amount, 832_750);
		assert.equal(c.extra, 157_250);
		assert.equal(c.conforming.rate, 6.5);
		assert.equal(c.conforming.monthly.principal_interest, Math.round(monthlyPi(832_750, 6.5, 30) * 100) / 100);
		assert.ok(c.jumbo.monthly.pmi > 0 && c.conforming.monthly.pmi === 0);
		assert.equal(c.diff, Math.round((c.jumbo.monthly.total - c.conforming.monthly.total) * 100) / 100);
	});

	it('gives null for a conforming loan or another loan type', () => {
		assert.equal(jumboCompare(B, 330_000, 6.5, 832_750, 0.25), null);
		assert.equal(jumboCompare({ ...B, loan_type: 'fha' }, 110_000, 6.5, 832_750, 0), null);
	});
});
