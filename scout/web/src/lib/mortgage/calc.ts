// Web mortgage calculator (owner, 2026-11-18). The server (scout/scout/core/mortgage.py) computes the defaults.
// This file recomputes the monthly lines for the temporary tweaks of the listing section (down payment, rate).
// A tweak is never stored. Each value is an estimate. Pure functions: no request, no DOM.

export type LoanType = 'conventional' | 'fha' | 'va';

/** Inputs of one listing from GET /api/mortgage/listings/{id} (field "basis"). */
export interface Basis {
	price: number;
	tax_annual: number;
	insurance_annual: number;
	hoa_monthly: number;
	loan_type: LoanType;
	term_years: number;
	/** [[ltv_above, annual_pct], ...] high to low. The first step below the LTV applies. */
	pmi_steps: [number, number][];
}

export interface Lines {
	principal_interest: number;
	tax: number;
	insurance: number;
	hoa: number;
	pmi: number;
	total: number;
}

export interface Loan {
	down_payment: number;
	down_pct: number;
	base_loan: number;
	loan_amount: number;
	ltv_pct: number;
}

export const FHA_UPFRONT_PCT = 1.75;

const round2 = (n: number) => Math.round(n * 100) / 100;

/** Monthly principal and interest of a fixed-rate loan. */
export function monthlyPi(principal: number, ratePct: number, years: number): number {
	const n = Math.trunc(years) * 12;
	if (principal <= 0 || n <= 0) return 0;
	const r = ratePct / 100 / 12;
	if (r <= 0) return principal / n;
	return (principal * r) / (1 - Math.pow(1 + r, -n));
}

export function vaFundingFeePct(downPct: number): number {
	if (downPct >= 10) return 1.25;
	if (downPct >= 5) return 1.5;
	return 2.15;
}

/** The loan of a down payment in percent of the price (0 to 100). */
export function loanFor(basis: Basis, downPct: number): Loan {
	const pct = Math.min(Math.max(downPct, 0), 100);
	const down = (basis.price * pct) / 100;
	const base = basis.price - down;
	let upfront = 0;
	if (basis.loan_type === 'fha') upfront = (base * FHA_UPFRONT_PCT) / 100;
	else if (basis.loan_type === 'va') upfront = (base * vaFundingFeePct(pct)) / 100;
	return {
		down_payment: round2(down),
		down_pct: round2(pct),
		base_loan: round2(base),
		loan_amount: round2(base + upfront),
		ltv_pct: basis.price > 0 ? round2((base / basis.price) * 100) : 0
	};
}

/** The annual mortgage insurance in percent of the loan at an LTV. */
export function insurancePct(steps: [number, number][], ltvPct: number): number {
	for (const [above, pct] of steps) if (ltvPct > above) return pct;
	return 0;
}

/** The monthly lines of a loan at a rate. */
export function lines(basis: Basis, loan: Loan, ratePct: number): Lines {
	const out = {
		principal_interest: round2(monthlyPi(loan.loan_amount, ratePct, basis.term_years)),
		tax: round2(basis.tax_annual / 12),
		insurance: round2(basis.insurance_annual / 12),
		hoa: round2(basis.hoa_monthly),
		pmi: round2((loan.base_loan * insurancePct(basis.pmi_steps, loan.ltv_pct)) / 100 / 12)
	};
	return { ...out, total: round2(out.principal_interest + out.tax + out.insurance + out.hoa + out.pmi) };
}

/** The rate of each year of a relative buydown schedule ("2-1" at 6.5 gives 4.5, 5.5, then 6.5). */
export function buydownYears(noteRate: number, schedule: string): { year: string; rate: number }[] {
	if (!/^[0-9](\.[0-9]{1,2})?(-[0-9](\.[0-9]{1,2})?){1,3}$/.test(schedule)) return [];
	const cuts = schedule.split('-').map(Number);
	while (cuts.length && cuts[cuts.length - 1] === 0) cuts.pop();
	const rows = cuts.map((cut, i) => ({ year: String(i + 1), rate: Math.round(Math.max(noteRate - cut, 0) * 1000) / 1000 }));
	rows.push({ year: `${cuts.length + 1}+`, rate: noteRate });
	return rows;
}

/** The years of a relative buydown: steps in points below the base, then the base ("3+"). */
export function relativeYears(base: number, steps: number[]): { year: string; rate: number }[] {
	const s = steps.slice(0, 3);
	while (s.length && s[s.length - 1] === 0) s.pop();
	const rows = s.map((cut, i) => ({ year: String(i + 1), rate: Math.round(Math.max(base - cut, 0) * 1000) / 1000 }));
	rows.push({ year: `${s.length + 1}+`, rate: base });
	return rows;
}

const g = (n: number) => String(Math.round(n * 1000) / 1000);
const pts = (n: number) => `${g(n)} point${n === 1 ? '' : 's'}`;

/** The hover text of a relative buydown. The same words as explain_relative() of the server. */
export function explainRelative(base: number, steps: number[], source: string): string {
	const parts = steps.map((s, i) => (i === 0 ? `${pts(s)} below the estimated market rate (${g(base)}%) in year 1` : `${pts(s)} below in year ${i + 1}`));
	return `Temporary discounted rate: ${parts.join(', ')}, then ${g(base)}% from year ${steps.length + 1}. Source: ${source}.`;
}

/** The listing tax rate in percent, or null when it is not plausible (0.1 to 3). The source stores a percent. */
export function taxRatePct(v: unknown): number | null {
	const n = typeof v === 'string' ? Number(v) : v;
	return typeof n === 'number' && Number.isFinite(n) && n >= 0.1 && n <= 3 ? n : null;
}

/** Parse a number field. Empty or bad text gives null. */
export function parseNumber(text: string, min: number, max: number): number | null {
	const t = text.trim().replace(/[,%$\s]/g, '');
	if (!t) return null;
	const n = Number(t);
	return Number.isFinite(n) && n >= min && n <= max ? n : null;
}

/** Debts as a percent of the monthly income (one decimal). Null with no income. */
export function ratio(part: number | null, incomeMonthly: number | null): number | null {
	if (!incomeMonthly || incomeMonthly <= 0 || part === null) return null;
	return Math.round((part / incomeMonthly) * 1000) / 10;
}

export function monthlyIncome(amount: number | null, period: 'monthly' | 'annual'): number | null {
	if (amount === null) return null;
	return period === 'annual' ? amount / 12 : amount;
}

const usd0 = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 });

/** Whole dollars, for example "$2,912". */
export function dollars(n: number | null | undefined): string {
	return typeof n === 'number' && Number.isFinite(n) ? usd0.format(n) : '–';
}

/** A rate, for example "6.5%" or "6.125%". */
export function pct(n: number | null | undefined): string {
	return typeof n === 'number' && Number.isFinite(n) ? `${Math.round(n * 1000) / 1000}%` : '–';
}
