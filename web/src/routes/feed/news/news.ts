// Types and text helpers of the news feed (work package NEWS-01). Each function returns plain text.
// No function returns HTML. A tile never shows a remote image: the E-7 policy blocks each image host
// except the app and img.scoutguide.net.

export type Region = 'utah' | 'boise';

export interface NewsItem {
	id: number;
	title: string;
	publisher: string | null;
	summary: string | null;
	url: string | null;
	category: string | null;
	published_at: string | null;
	region: Region;
	source: string;
	hidden: boolean;
}

export interface NewsPage {
	items: NewsItem[];
	next_cursor: string | null;
}

export interface NewsMeta {
	regions: Region[];
	categories: { key: string; count: number }[];
	feed_categories: string[];
}

export interface Feed {
	id: number;
	name: string;
	feed_url: string;
	host: string;
	region: Region;
	category: string;
	area_filter: boolean;
	match_terms: string[];
	enabled: boolean;
	note: string | null;
	last_fetched_at: string | null;
	last_status: string | null;
	last_http_status: number | null;
	last_item_count: number | null;
	last_error: string | null;
	updated_at: string;
	updated_by: string;
}

export interface Provider {
	key: string;
	enabled: boolean;
	paused_until: string | null;
	pause_reason: string | null;
	daily_request_budget: number | null;
}

export interface FeedList {
	feeds: Feed[];
	providers: Provider[];
	max_enabled: number;
}

export const REGION_LABELS: Record<Region, string> = { utah: 'Utah area', boise: 'Boise area' };

const CATEGORY_LABELS: Record<string, string> = {
	local: 'Local',
	real_estate: 'Real estate',
	development: 'Development',
	government: 'Government',
	transportation: 'Transportation',
	business: 'Business',
	community: 'Community',
	policy: 'Policy',
	market: 'Market',
	infrastructure: 'Infrastructure'
};

export function categoryLabel(key: string | null): string {
	if (!key) return 'Other';
	return CATEGORY_LABELS[key] ?? key.replace(/_/g, ' ');
}

/**
 * URL scheme check (third check after the worker and the API). Return the link only when it is
 * http or https with a host. Else return null, and the tile shows no link.
 */
export function safeHref(url: string | null): string | null {
	if (!url) return null;
	let parsed: URL;
	try {
		parsed = new URL(url);
	} catch {
		return null;
	}
	if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') return null;
	if (!parsed.hostname || parsed.username || parsed.password) return null;
	return parsed.href;
}

export function hostOf(url: string | null): string {
	const href = safeHref(url);
	return href ? new URL(href).hostname.replace(/^www\./, '') : '';
}

/** Short age text, for example "3 h ago" or "Nov 2". */
export function age(iso: string | null, now: Date = new Date()): string {
	if (!iso) return '';
	const t = new Date(iso);
	if (Number.isNaN(t.getTime())) return '';
	const minutes = Math.round((now.getTime() - t.getTime()) / 60000);
	if (minutes < 1) return 'now';
	if (minutes < 60) return `${minutes} min ago`;
	const hours = Math.round(minutes / 60);
	if (hours < 24) return `${hours} h ago`;
	const days = Math.round(hours / 24);
	if (days < 7) return `${days} d ago`;
	return t.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
}

/** The first letter of the publisher, for the tile badge. */
export function initial(item: NewsItem): string {
	const text = (item.publisher ?? hostOf(item.url) ?? '').trim();
	return text ? text.charAt(0).toUpperCase() : '•';
}
