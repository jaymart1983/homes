// Types and text helpers of the Jobs page usage panel (work package L12).
// The values come from GET /api/jobs/usage (scout/scout/api/jobs.py). Each helper returns plain text.

export interface ProviderEvent {
	at: string;
	kind: string;
	reason_code: string;
	status_code: number | null;
	paused_until: string | null;
}

export interface KeyFile {
	state: 'present' | 'missing' | 'invalid' | 'not_reported';
	present: boolean;
	last4: string | null;
	checked_at: string | null;
}

export interface ProviderUsage {
	key: string;
	name: string;
	enabled: boolean;
	paused: boolean;
	paused_until: string | null;
	pause_reason: string | null;
	block_count: number;
	paid: boolean;
	enable_refusal: string | null;
	billing: {
		mode: 'free' | 'credits' | 'pro';
		credit_price_usd: number | null;
		plan_fee_usd: number | null;
		plan_included: number | null;
		overage_price_usd: number | null;
		monthly_cap_usd: number | null;
		budget_phase: string;
		alert_target_credits: number | null;
	};
	usage: {
		day: string;
		month: string;
		requests_today: number;
		credits_today: number;
		refused_today: number;
		requests_month: number;
		credits_month: number;
		spend_month_usd: number | null;
		monthly_credit_cap: number | null;
		daily_credit_limit: number | null;
		cap_source: string | null;
		settings_error: string | null;
	};
	forecast: {
		credits: number;
		listing_credits: number;
		flood_info_credits: number;
		flood_info_used: number;
		flood_info_included: boolean;
		flood_info_cap: number | null;
		remaining_credits: number;
		spend_usd: number | null;
		day_of_month: number;
		days_in_month: number;
		over_cap: boolean;
		plan_low: number | null;
		plan_high: number | null;
	};
	balance: {
		credits: number | null;
		at: string | null;
		runway_days: number | null;
		purchase_need: number | null;
	};
	key_file: KeyFile | null;
	events: ProviderEvent[];
}

export interface UsageResponse {
	global_pause: boolean;
	timezone: string;
	day: string | null;
	providers: ProviderUsage[];
}

const num = new Intl.NumberFormat('en-US');
const usd = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', minimumFractionDigits: 2, maximumFractionDigits: 2 });

export function credits(v: number | null | undefined): string {
	return typeof v === 'number' && Number.isFinite(v) ? `${num.format(v)} credits` : 'unknown';
}

export function money(v: number | null | undefined): string {
	return typeof v === 'number' && Number.isFinite(v) ? usd.format(v) : 'unknown';
}

export function when(v: string | null | undefined): string {
	if (!v) return 'never';
	const d = new Date(v);
	return Number.isNaN(d.getTime()) ? v : d.toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
}

/** Text of the key presence (subsystem-listings.md 10.1 step 7). It shows the last 4 characters only. */
export function keyText(k: KeyFile): string {
	switch (k.state) {
		case 'present':
			return `Key present, ends in ${k.last4 ?? '????'}`;
		case 'missing':
			return 'Key missing. The worker found no key file.';
		case 'invalid':
			return 'Key not valid. The key file has a bad value.';
		default:
			return 'Key state not reported. The worker did not report in the last 3 hours.';
	}
}

export function stateText(p: ProviderUsage, globalPause: boolean): string {
	if (!p.enabled) return 'Off';
	if (p.paused) return `Paused until ${when(p.paused_until)}`;
	if (globalPause) return 'On, but the global pause stops all requests';
	return 'On';
}

export function billingText(p: ProviderUsage): string {
	const b = p.billing;
	if (b.mode === 'credits') return `Credits at ${b.credit_price_usd ?? '?'} USD each`;
	if (b.mode === 'pro') return `Plan: ${money(b.plan_fee_usd)} for ${credits(b.plan_included)}`;
	return 'Free (no credits)';
}

export function capText(p: ProviderUsage): string {
	const cap = p.usage.monthly_credit_cap;
	if (cap === null) return 'No monthly credit cap';
	const source = p.usage.cap_source === 'code_ceiling' ? 'code ceiling of 50 USD' : 'setting';
	return `${credits(cap)} (${source})`;
}

export function eventText(e: ProviderEvent): string {
	const status = e.status_code ? ` (HTTP ${e.status_code})` : '';
	return `${when(e.at)}: ${e.kind.replace('_', ' ')}, ${e.reason_code.replaceAll('_', ' ')}${status}`;
}
