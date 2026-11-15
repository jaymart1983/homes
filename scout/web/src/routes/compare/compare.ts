// Types and text formats of the compare view (work package CMP-01).
// Each function returns plain text. No function returns HTML.

export interface AreaOption {
	slug: string;
	name: string;
	kind: string;
	region: string;
	parent: string | null;
}

export interface Source {
	slug: string;
	name: string;
	attribution: string | null;
}

export interface Cell {
	area: string;
	value: number | null;
	source?: string;
	period?: string;
	period_start?: string;
	period_end?: string;
	from_area?: string | null;
}

export interface Row {
	measure: string;
	label: string;
	unit: string;
	source: Source;
	cells: Cell[];
}

export interface Group {
	key: string;
	label: string;
	rows: Row[];
}

export interface Cards {
	areas: AreaOption[];
	as_of: string;
	groups: Group[];
	notes: string[];
}

export interface TrendPoint {
	period_start: string;
	period_end: string;
	period: string;
	value: number | null;
}

export interface MarketTrend {
	measure: string;
	label: string;
	unit: string;
	source: Source | null;
	sources_available: string[];
	areas: AreaOption[];
	series: { area: string; name: string; points: TrendPoint[] }[];
}

export interface HistoryPoint {
	start: string;
	end: string;
	// Each value is null for a bucket that ends before the history start.
	listing_new: number | null;
	listing_active: number | null;
	listing_avg_dom: number | null;
	listing_removed: number | null;
}

export interface ListingTrend {
	metrics: { key: keyof HistoryPoint; label: string; unit: string }[];
	bucket: string;
	start: string;
	end: string;
	history_start: string | null;
	source: Source;
	series: { area: string; name: string; points: HistoryPoint[] }[];
	notes: string[];
}

export interface BudgetSample {
	id: number;
	address_line: string;
	city: string | null;
	state: string | null;
	list_price: number;
	beds: number | null;
	baths: number | null;
	sqft: number | null;
	list_date: string | null;
}

export interface Budget {
	source: Source;
	areas: {
		area: string;
		name: string;
		active_count: number;
		median_sqft: number | null;
		median_price: number | null;
		samples: BudgetSample[];
	}[];
}

// The market measures of core.market_stat (scout/scout/core/compare.py MARKET_MEASURES).
export const MARKET_MEASURES: { key: string; label: string }[] = [
	{ key: 'median_list_price', label: 'Median list price' },
	{ key: 'median_sale_price', label: 'Median sale price' },
	{ key: 'median_price_per_sqft', label: 'Median price for each sq ft' },
	{ key: 'active_listings', label: 'Active listings' },
	{ key: 'new_listings', label: 'New listings' },
	{ key: 'homes_sold', label: 'Homes sold' },
	{ key: 'months_of_supply', label: 'Months of supply' },
	{ key: 'median_days_on_market', label: 'Median days on market' },
	{ key: 'sale_to_list_ratio', label: 'Sale-to-list ratio' },
	{ key: 'price_drops_share', label: 'Share with a price drop' }
];

const usd = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 });
const num = new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 });
const pct = new Intl.NumberFormat('en-US', { style: 'percent', maximumFractionDigits: 1 });

/** Text of one value in its unit. */
export function valueText(value: number | null | undefined, unit: string): string {
	if (value === null || value === undefined || !Number.isFinite(value)) return 'No data';
	switch (unit) {
		case 'USD':
			return usd.format(value);
		case 'share':
		case 'ratio':
			return pct.format(value);
		case 'percent':
			return `${num.format(value)} %`;
		case 'F':
			return `${num.format(value)} °F`;
		case 'in':
			return `${num.format(value)} in`;
		default:
			return unit ? `${num.format(value)} ${unit}` : num.format(value);
	}
}

/** Short axis text of one value. */
export function axisText(value: number, unit: string): string {
	if (unit === 'USD') {
		if (Math.abs(value) >= 1_000_000) return `$${num.format(value / 1_000_000)}M`;
		if (Math.abs(value) >= 1_000) return `$${Math.round(value / 1_000)}k`;
		return `$${num.format(value)}`;
	}
	if (unit === 'share' || unit === 'ratio') return pct.format(value);
	return num.format(value);
}

/** Read the area list from the query string ?areas=a,b. */
export function areasFromQuery(search: string): string[] {
	const raw = new URLSearchParams(search).get('areas') ?? '';
	return raw
		.split(',')
		.map((s) => s.trim())
		.filter((s) => /^[a-z0-9][a-z0-9-]{0,79}$/.test(s))
		.slice(0, 4);
}
