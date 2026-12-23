// Answers of /api/mortgage (scout/scout/api/mortgage.py). Each number is an estimate.
import type { Basis, CashPlan, Lines, LoanType, PlanInputs } from './calc';

export interface Market {
	rate_pct: number;
	source: 'cfpb' | 'pmms';
	label: string;
	as_of: string | null;
	stale: boolean;
}

export interface CashToClose {
	down_payment: number;
	closing_costs: number;
	prepaids: number;
	short_usd: number;
	points_cost: number;
	credits: number;
	total: number;
}

export interface YearRow {
	year: string;
	rate: number;
	monthly: Lines;
}

/** A relative temporary buydown: steps in points below the base rate, then the base rate. */
export interface Temporary {
	steps: number[];
	base_rate_pct: number;
	years: YearRow[];
	explain: string;
	token: string;
	subsidy_usd: number;
}

export interface Scenario {
	key: string;
	label: string;
	rate_pct: number;
	monthly: Lines;
	kind?: 'fixed' | 'relative_buydown';
	temporary?: Temporary;
	source?: string;
	as_of?: string | null;
	points?: number;
	lock_expires?: string | null;
	cash_to_close?: CashToClose;
}

export interface Incentive {
	id: number | null;
	kind: 'relative_buydown' | 'permanent_buydown' | 'seller_credit' | 'advertised_rate' | 'other';
	schedule: string | null;
	steps: number[];
	points: number | null;
	fees_usd: number | null;
	temporary: boolean;
	explain: string | null;
	token: string | null;
	teaser_monthly?: Lines;
	rate_pct: number | null;
	credit_usd: number | null;
	conditions: string;
	lender: string;
	expires_on: string | null;
	source: 'description' | 'photo' | 'research';
	source_ref: string;
	label: string;
	years: YearRow[];
	effective_rate_pct: number | null;
	monthly: Lines | null;
}

/** One column of the listing view (owner, 2026-11-18): conventional, or conventional with the incentive. */
export interface Column {
	rate_pct: number;
	rate_note: string;
	monthly: Lines;
	down_payment: number;
	down_pct: number;
	loan_amount: number;
	ltv_pct: number;
	cash_to_close: CashToClose;
	cash_plan: CashPlan | null;
	plan_inputs: PlanInputs;
}

export interface IncentiveColumn extends Column {
	from: 'listing' | 'offer';
	kind: 'relative_buydown' | 'permanent_buydown' | 'seller_credit' | 'advertised_rate' | 'fixed';
	label: string;
	source: string;
	steps: number[];
	years: YearRow[];
	explain: string | null;
	temporary: boolean;
	long_rate_pct: number;
	long_monthly: Lines;
	long_from: string | null;
}

/** One side of the jumbo compare. */
export interface CompareSide {
	rate_pct: number;
	monthly: Lines;
	down_payment: number;
	down_pct: number;
	loan_amount: number;
}

/** Jumbo or conforming (owner, 2026-11-20): conforming_view() of the server. Conventional loans only. */
export interface ConformingView {
	/** The FHFA baseline conforming loan limit (one unit), or the custom setting. */
	limit: number;
	/** The FHFA year of the limit. Null: a custom limit. */
	limit_year: number | null;
	status: 'jumbo' | 'conforming';
	headroom: number;
	extra_down: number;
	/** The jumbo market rate minus the conforming market rate. 0 when one of them is missing. */
	spread_pct: number;
	compare: {
		jumbo: CompareSide;
		conforming: CompareSide & { rate_note: string; ltv_pct: number };
		extra_down: number;
		diff_monthly: number;
		rate_same: boolean;
	} | null;
}

export interface ListingEstimate {
	conventional: Column | null;
	incentive: IncentiveColumn | null;
	conforming: ConformingView | null;
	label: string;
	listing_id: number;
	price: number;
	down_payment: number;
	down_pct: number;
	loan_amount: number;
	ltv_pct: number;
	loan_type: LoanType;
	rate_type: string;
	term_years: number;
	tax: { annual: number; rate_pct: number; source: string };
	insurance: { annual: number; source: string };
	hoa: { monthly: number; known: boolean };
	market: Market | null;
	note_rate_pct: number | null;
	scenarios: Scenario[];
	incentives: Incentive[];
	cash_to_close: CashToClose;
	notes: string[];
	profile_set: boolean;
	basis: Basis;
	ratios: { dti: number | null; front_end: number | null; back_end: number | null };
	cash_available: number | null;
}

export interface Profile {
	income_amount: number | null;
	income_period: 'monthly' | 'annual';
	borrower1_score: number | null;
	borrower2_score: number | null;
	monthly_debts: number | null;
	down_cash: number | null;
	down_pct: number | null;
	closing_reserve: number | null;
	loan_type: LoanType;
	jumbo_aware: boolean;
	term_years: 15 | 30;
	points_max: number;
	pmi_rate_pct: number | null;
	tax_rate_slco_pct: number | null;
	tax_rate_utah_pct: number | null;
	tax_rate_other_pct: number | null;
	insurance_annual: number | null;
	closing_cost_pct: number;
}

export interface Offer {
	id?: number;
	kind: 'fixed' | 'relative_buydown';
	steps: number[];
	lender: string;
	rate_pct: number | null;
	apr_pct: number | null;
	points: number;
	lender_credits: number;
	lock_days: number | null;
	lock_expires: string | null;
	fees: number;
	notes: string;
}

export interface AvailableMortgageProfile {
	user_id: number;
	display_name: string;
	access: 'owner' | 'edit' | 'view';
	mine: boolean;
	has_profile: boolean;
}

export interface ProfileView {
	owner_user_id?: number;
	owner_name?: string | null;
	access?: 'owner' | 'edit' | 'view';
	mine?: boolean;
	available_profiles?: AvailableMortgageProfile[];
	profile: Profile | null;
	offers: Offer[];
	income_monthly: number | null;
	ratios: { dti: number | null };
	market: Market | null;
	market_basis: { loan_type: string; term_years: number; ltv_pct: number };
	label: string;
}

export const EMPTY_PROFILE: Profile = {
	income_amount: null,
	income_period: 'annual',
	borrower1_score: null,
	borrower2_score: null,
	monthly_debts: null,
	down_cash: null,
	down_pct: 20,
	closing_reserve: null,
	loan_type: 'conventional',
	jumbo_aware: true,
	term_years: 30,
	points_max: 0,
	pmi_rate_pct: null,
	tax_rate_slco_pct: null,
	tax_rate_utah_pct: null,
	tax_rate_other_pct: null,
	insurance_annual: null,
	closing_cost_pct: 3
};

/** One public rate row of "Get rates" (GET /api/mortgage/rates). Not a loan offer. */
export interface QuoteRow {
	id: number;
	source: string;
	product: string;
	loan_type: string;
	term_years: number | null;
	rate_pct: number;
	apr_pct: number | null;
	points: number | null;
	as_of: string | null;
	url: string;
	assumptions: string;
	matched: boolean;
}

export interface QuoteSource {
	key: string;
	label: string;
	kind: 'lender' | 'index';
	note: string;
	url: string;
	status: { outcome: 'ok' | 'off' | 'needs_key' | 'error'; note: string; fetched_at: string } | null;
	rows: QuoteRow[];
}

export interface QuotesView {
	query: { loan_type: string; term_years: number; ltv_pct: number; credit_band: number | null };
	sources: QuoteSource[];
	median_pct: number | null;
	matched: number;
	pinned: { quote_id: number; label: string; rate_pct: number; as_of: string | null } | null;
	fetching: boolean;
	queued?: boolean;
	cached?: boolean;
}
