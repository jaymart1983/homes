// Area report of the listing panel (work package AI-8b, subsystem-area-intel.md sections 3.1 to 3.3).
// The server is scout/scout/api/area_report.py. Each request goes to the app origin.
// The app server sends no outbound request for these routes. Only the worker gets the report data.
// Each function returns plain text or data. No function returns HTML.
import { api } from '../api';
import type { FeatureCollection } from '../map/layers';

export type Part = 'house_permit' | 'activity' | 'plan' | 'parcel';
export type ReportState = 'queued' | 'queued_next_day' | 'running' | 'done' | 'partial' | 'error' | 'refused';
export type Outcome = 'ok' | 'empty' | 'error' | 'truncated' | 'cached' | 'off' | 'denied' | 'blocked' | 'budget';

export interface Source {
	layer_key: string;
	outcome: Outcome;
	http_status: number | null;
	error_text: string | null;
	item_count: number;
	stale: boolean;
	state_note: string | null;
}

export interface Item {
	item_type: 'permit' | 'activity' | 'plan';
	item_id: number;
	part: 'house_permit' | 'activity' | 'plan';
	layer_key: string;
	kind: string | null;
	relation: string;
	distance_m: number | null;
	band_mi: number | null;
	permit_number: string | null;
	title: string | null;
	description: string | null;
	status: string | null;
	agency: string | null;
	plan_name: string | null;
	land_use: string | null;
	starts_on: string | null;
	ends_on: string | null;
	hearing_on: string | null;
	full_closure: boolean | null;
	start_year: number | null;
	value_usd: number | null;
	link_url: string | null;
	source_stale: boolean | null;
}

export interface CityLink {
	area?: string;
	area_name?: string;
	kind: string;
	url: string;
	search_url?: string | null;
	verified?: boolean;
}

export interface HousePermitSummary {
	status?: 'found' | 'empty' | 'no_layer' | 'not_checked';
	count?: number;
	text?: string | null;
	stale?: boolean;
	apn?: string | null;
	links?: CityLink[];
}

export interface Summary {
	house_permit?: HousePermitSummary;
	long_range_after_year?: number;
	failed_layers?: string[];
}

export interface Report {
	report_id: number;
	listing_id: number;
	state: ReportState;
	parts: Part[];
	radius_m: number;
	radius_mi: number;
	requested_at: string;
	finished_at: string | null;
	refused_reason: string | null;
	summary: Summary | null;
	sources: Source[];
	items: Item[];
	item_total: number;
}

export interface Limits {
	daily_limit: number;
	used_today: number;
	remaining_today: number;
	refresh_available_at: string | null;
}

export interface ReportView {
	current: Report | null;
	stored: Report | null;
	limits: Limits;
}

export interface Parcel {
	apn: string;
	tax_year: number | null;
	acres: number | null;
	land_use_code: string | null;
	market_value: number | null;
	land_value: number | null;
	building_value: number | null;
	taxable_value: number | null;
	tax_district: string | null;
	tax_rate: number | null;
	year_built: number | null;
	building_sqft: number | null;
	zoning: string | null;
	zoning_class: string | null;
	zoning_code_url: string | null;
	future_land_use: string | null;
	subdivision: string | null;
	lot: string | null;
	block: string | null;
	legal_desc: string | null;
	last_vesting_entry: string | null;
	layer_key: string | null;
}

export interface District {
	name: string;
	kind: string;
	rate_info: number | null;
	layer_key: string;
}

export interface ParcelDocument {
	doc_ref: string;
	ref_kind: string;
	doc_type: string | null;
	recorded_on: string | null;
	link_url: string | null;
	layer_key: string;
}

export interface AttributeLayer {
	layer_key: string;
	source: string;
	attribution: string | null;
	source_url: string | null;
	seen_at: string | null;
	rows: Record<string, unknown>[];
}

export interface Detail {
	report_id: number;
	parcel: Parcel | null;
	districts: District[];
	documents: ParcelDocument[];
	attributes: AttributeLayer[];
	links: CityLink[];
}

export interface Choice {
	permits: boolean;
	activity: boolean;
	parcel: boolean;
	radius: number;
}

export const RADIUS_CHOICES = [0.25, 0.5, 1];
export const DEFAULT_CHOICE: Choice = { permits: true, activity: true, parcel: true, radius: 1 };
/** The server puts this text in the summary of an empty or stale house permit result (design section 3.2). */
export const EMPTY_PERMIT_TEXT = 'No record in this source. This does not prove that no permit exists. Check the city permit search.';
/** Poll time of an open report. The web app has no event stream. */
export const POLL_MS = 3000;
export const POLL_MAX = 100;

/**
 * Load the newest report, the stored report and the limits.
 * storedId selects one finished report as the stored report. Without it, the newest finished report is the stored report.
 */
export function loadReport(listingId: number, signal?: AbortSignal, storedId: number | null = null): Promise<ReportView> {
	const query = storedId === null ? '' : `?stored=${storedId}`;
	return api<ReportView>(`/api/listings/${listingId}/area-report${query}`, { signal });
}

export function loadDetail(listingId: number, reportId: number, signal?: AbortSignal): Promise<Detail> {
	return api<Detail>(`/api/listings/${listingId}/area-report/${reportId}/detail`, { signal });
}

export function loadFeatures(listingId: number, reportId: number, signal?: AbortSignal): Promise<FeatureCollection> {
	return api<FeatureCollection>(`/api/listings/${listingId}/area-report/${reportId}/features`, { signal });
}

export function requestReport(listingId: number, parts: Part[], radius: number, refresh: boolean): Promise<{ created: boolean; report: Report; limits: Limits }> {
	return api(`/api/listings/${listingId}/area-report`, { method: 'POST', body: { parts, radius_mi: radius, refresh } });
}

/** Check boxes to parts (design section 3.1). "Activity nearby" is the parts activity and plan. */
export function partsOf(c: Choice): Part[] {
	const out: Part[] = [];
	if (c.permits) out.push('house_permit');
	if (c.activity) out.push('activity', 'plan');
	if (c.parcel) out.push('parcel');
	return out;
}

/**
 * True when the stored report has exactly the selected parts, and the selected radius for "Activity nearby".
 * Only then is the button a refresh. A different selection is a normal request, so the server can answer
 * with a fresh report that covers it. A refresh of a narrow selection cannot use the one refresh of 24 hours.
 */
export function sameChoice(stored: Report | null, c: Choice): boolean {
	if (!stored) return false;
	const parts = partsOf(c);
	if (parts.length === 0 || parts.length !== new Set(stored.parts).size) return false;
	if (!parts.every((p) => stored.parts.includes(p))) return false;
	return !c.activity || stored.radius_mi === c.radius;
}

export function isFinished(r: Report | null): boolean {
	return !!r && (r.state === 'done' || r.state === 'partial');
}

export function isOpen(r: Report | null): boolean {
	return !!r && (r.state === 'queued' || r.state === 'queued_next_day' || r.state === 'running');
}

function stamp(v: string | null): string {
	if (!v) return '';
	const d = new Date(v);
	if (Number.isNaN(d.getTime())) return v;
	const p = (n: number) => String(n).padStart(2, '0');
	return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

/** The status line of section 3.1. */
export function statusLine(r: Report | null): string {
	if (!r) return 'No report';
	switch (r.state) {
		case 'queued':
			return 'Requested';
		case 'queued_next_day':
			return 'Waiting for tomorrow (daily limit)';
		case 'running':
			return 'Running';
		case 'done':
			return `Done ${stamp(r.finished_at)}`.trim();
		case 'partial': {
			const n = r.sources.filter((s) => FAILED.has(s.outcome)).length || r.summary?.failed_layers?.length || 0;
			return n ? `Done with ${n} failed ${n === 1 ? 'source' : 'sources'}` : `Done ${stamp(r.finished_at)}`.trim();
		}
		case 'error':
			return 'Failed';
		default:
			return 'Refused';
	}
}

const FAILED = new Set<Outcome>(['error', 'denied', 'blocked', 'budget']);

const OUTCOME: Record<Outcome, { label: string; tip: string }> = {
	ok: { label: 'OK', tip: 'The source gave a result.' },
	empty: { label: 'Empty', tip: 'The source gave no record.' },
	error: { label: 'Error', tip: 'The request failed.' },
	truncated: { label: 'Truncated', tip: 'The source has more records than the page limit.' },
	cached: { label: 'Cached', tip: 'A stored result that is younger than the cache time.' },
	off: { label: 'Off', tip: 'The layer is off.' },
	denied: { label: 'Denied', tip: 'The egress allowlist refused the URL.' },
	blocked: { label: 'Blocked', tip: 'The source answered HTTP 403 or 429.' },
	budget: { label: 'Budget', tip: 'The daily limit or the report limit of the host is reached.' }
};

/** Text of one source outcome: the label, the HTTP status of a failure and the count of a result. */
export function outcomeText(s: Source): string {
	const label = OUTCOME[s.outcome]?.label ?? s.outcome;
	if ((s.outcome === 'error' || s.outcome === 'blocked') && s.http_status) return `${label} (HTTP ${s.http_status})`;
	if (s.outcome === 'truncated') return `${label} (${s.item_count})`;
	if ((s.outcome === 'ok' || s.outcome === 'cached') && s.item_count) return `${label} (${s.item_count})`;
	return label;
}

export function outcomeTip(s: Source): string {
	return [OUTCOME[s.outcome]?.tip, s.error_text].filter(Boolean).join(' ');
}

export function isFailed(s: Source): boolean {
	return FAILED.has(s.outcome);
}

export interface Band {
	key: string;
	label: string;
	items: Item[];
}

const BANDS: { max: number; label: string }[] = [
	{ max: 0.25, label: '0 to 0.25 mi' },
	{ max: 0.5, label: '0.25 to 0.5 mi' },
	{ max: 1, label: '0.5 to 1 mi' }
];

/** The three distance bands with the activity items and the nearby permits. A band has 0 or more items. */
export function bands(r: Report): Band[] {
	const nearby = r.items.filter((i) => i.part === 'activity');
	return BANDS.map((b, n) => ({
		key: String(b.max),
		label: b.label,
		items: nearby.filter((i) => {
			const band = i.band_mi ?? 1;
			return band <= b.max && (n === 0 || band > BANDS[n - 1].max);
		})
	}));
}

export function housePermits(r: Report): Item[] {
	return r.items.filter((i) => i.part === 'house_permit');
}

/** The future land use at the listing point (a plan item with the kind future_land_use). */
export function futureLandUse(r: Report): Item[] {
	return r.items.filter((i) => i.part === 'plan' && i.kind === 'future_land_use');
}

/** Plan projects by start year. An item with no start year is in the default group (design section 3.2). */
export function planGroups(r: Report): { lastYear: number; near: Item[]; longRange: Item[] } {
	const lastYear = r.summary?.long_range_after_year ?? new Date().getFullYear() + 5;
	const plans = r.items.filter((i) => i.part === 'plan' && i.kind !== 'future_land_use');
	const byYear = (a: Item, b: Item) => (a.start_year ?? 0) - (b.start_year ?? 0);
	return {
		lastYear,
		near: plans.filter((i) => i.start_year === null || i.start_year <= lastYear).sort(byYear),
		longRange: plans.filter((i) => i.start_year !== null && i.start_year > lastYear).sort(byYear)
	};
}

export function miles(m: number | null): string {
	if (m === null || !Number.isFinite(m)) return '';
	return `${(m / 1609.344).toFixed(2)} mi`;
}

const KIND_TEXT: Record<string, string> = {
	building: 'Building permit',
	right_of_way: 'Right-of-way permit',
	shovels: 'Permit (Shovels)',
	closure: 'Closure',
	road_project: 'Road project',
	roadwork_event: 'Roadwork',
	development: 'Development',
	rtp_project: 'Regional plan',
	tip_project: 'TIP project',
	cip_project: 'Capital project',
	five_year_plan: 'Five-year plan',
	general_plan_area: 'General plan area'
};

export function kindText(kind: string | null): string {
	if (!kind) return '';
	return KIND_TEXT[kind] ?? kind.replaceAll('_', ' ');
}

const LINK_TEXT: Record<string, string> = {
	permit_portal: 'City permit search',
	permit_report: 'Permit reports',
	agendas: 'Agendas',
	general_plan: 'General plan',
	recorder_search: 'Recorder search'
};

export function linkText(l: CityLink): string {
	return LINK_TEXT[l.kind] ?? l.kind.replaceAll('_', ' ');
}

/** Text of one raw attribute value for the drawer. */
export function attributeText(v: unknown): string {
	if (v === null || v === undefined) return '—';
	if (typeof v === 'object') return JSON.stringify(v);
	return String(v);
}

export function percent(rate: number | null, digits = 4): string {
	return rate === null || !Number.isFinite(rate) ? '' : `${(rate * 100).toFixed(digits)}%`;
}
