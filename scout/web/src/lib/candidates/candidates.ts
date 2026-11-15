// Types and helpers of the candidate inbox and the research tab (work package AG-9).
// The server rules are in scout/scout/core/candidates.py. The API is scout/scout/api/candidates.py.
import { api } from '../api';

export type Verdict = 'yes' | 'unclear' | 'not_shown' | 'no';
export type ListName = 'new' | 'weak' | 'favorite' | 'not_for_us';
export type NewFilter = 'all' | 'verified' | 'screen_only' | 'not_shown';
export type CandidateState = 'new' | 'favorite' | 'not_for_us';

export interface Box {
	x: number;
	y: number;
	w: number;
	h: number;
}

export interface Evidence {
	photo_key: string;
	status: 'ok' | 'removed';
	seq: number | null;
	seq_at_review: number | null;
	region: string | null;
	box: Box | null;
}

export interface Chip {
	finding_id: number;
	criterion_id: number;
	key: string;
	label: string;
	importance: 'must' | 'nice';
	stage: 'screen' | 'verify';
	model: string;
	verdict: Verdict;
	confidence: 'high' | 'medium' | 'low';
	reason: string;
	basis: string;
	created_at: string | null;
	evidence: Evidence[];
	photo_removed: boolean;
	my_feedback: 'wrong' | 'correct' | null;
	wrong_count: number;
}

export interface ResearchStatus {
	code: 'queued' | 'running' | 'ready' | 'weekly_limit' | 'failed';
	text: string;
	job_id: number | null;
	not_before: string | null;
	report_ready: boolean;
}

export interface CardListing {
	id: number;
	address_line: string | null;
	unit: string | null;
	city: string | null;
	state: string | null;
	postal_code: string | null;
	area: string | null;
	status: string | null;
	list_price: number | null;
	beds: number | null;
	baths: number | null;
	sqft: number | null;
	list_date: string | null;
}

export interface CandidateItem {
	listing: CardListing;
	saved_search_id: number;
	saved_search_name: string | null;
	candidate_id: number | null;
	screen_item_id: number | null;
	state: CandidateState | null;
	result: 'weak' | 'low_score' | null;
	verified: boolean;
	not_shown: boolean;
	score: number | null;
	reason: string | null;
	reviewed_at: string | null;
	decided_by: string | null;
	decided_at: string | null;
	cover: { seq: number; medium: string } | null;
	chips: Chip[];
	marks: { user_id: number; user_name: string; is_favorite: boolean; dismissed: boolean }[];
	research: ResearchStatus | null;
	label: string;
}

export type Counts = Record<ListName, number>;

export interface Inbox {
	list: ListName;
	filter: NewFilter | null;
	items: CandidateItem[];
	next_cursor: string | null;
	counts: Counts;
	label: string;
}

export const CARD_LABEL = 'AI finding. Check the photo.';

export const VERDICT_TEXT: Record<Verdict, string> = {
	yes: 'Yes',
	unclear: 'Unclear',
	not_shown: 'Not shown',
	no: 'No'
};

const REASON_TEXT: Record<string, string> = {
	new: 'New listing',
	price_band: 'The price moved into your filter',
	new_photos: 'New photos',
	new_text: 'New description',
	criteria_change: 'Your criteria changed',
	manual: 'Requested review',
	backlog: 'Earlier listing'
};

export function reasonText(reason: string | null): string {
	return reason ? (REASON_TEXT[reason] ?? reason) : '';
}

/** The accessible text of one chip: the criterion, the verdict, and "photo removed" when it applies. */
export function chipText(c: Chip): string {
	return `${c.label}: ${VERDICT_TEXT[c.verdict] ?? c.verdict}${c.photo_removed ? ' (photo removed)' : ''}`;
}

const PORTAL = /(^|\.)(redfin\.com|zillow\.com|realtor\.com|homes\.com|trulia\.com|cdn-redfin\.com|rdcpix\.com|zillowstatic\.com)$/;

/** Return the URL when it is an https URL with no user name and not on a listing portal. Else null. */
export function safeHttps(url: unknown): string | null {
	if (typeof url !== 'string' || !url.startsWith('https://')) return null;
	try {
		const u = new URL(url);
		if (u.protocol !== 'https:' || u.username || u.password || PORTAL.test(u.hostname)) return null;
		return url;
	} catch {
		return null;
	}
}

export function loadInbox(list: ListName, filter: NewFilter, cursor: string | null, signal?: AbortSignal): Promise<Inbox> {
	const q = new URLSearchParams({ list });
	if (list === 'new' && filter !== 'all') q.set('filter', filter);
	if (cursor) q.set('cursor', cursor);
	return api<Inbox>(`/api/candidates?${q}`, { signal });
}

export interface StateAnswer {
	candidate: { candidate_id: number; state: CandidateState; created: boolean };
	job: { job_id: number; created: boolean } | null;
	research: ResearchStatus | null;
}

export function setState(item: CandidateItem, state: CandidateState): Promise<StateAnswer> {
	return api<StateAnswer>('/api/candidates/state', {
		method: 'POST',
		body: { listing_id: item.listing.id, saved_search_id: item.saved_search_id, state }
	});
}

export function setFindingWrong(findingId: number, wrong: boolean): Promise<{ my_feedback: 'wrong' | null }> {
	return api(`/api/findings/${findingId}/feedback`, { method: 'PUT', body: { wrong } });
}

export function setItemWrong(reportId: number, itemKey: string, wrong: boolean): Promise<{ my_feedback: 'wrong' | null }> {
	return api(`/api/research-reports/${reportId}/feedback`, { method: 'PUT', body: { wrong, item_key: itemKey } });
}

// Research report --------------------------------------------------------------------------------------

export interface ReportSource {
	url: string;
	host: string;
	accessed: string | null;
	link: boolean;
	unverified: boolean;
}

export interface ReportItem {
	key: string;
	type: string;
	text: string;
	photos: { photo_key: string; status: 'ok' | 'removed'; seq: number | null }[];
	refs: { key: string; panel: string; label: string }[];
	source: ReportSource | null;
	my_feedback: 'wrong' | 'correct' | null;
	wrong_count: number;
}

export interface Report {
	report_id: number;
	job_id: number;
	created_at: string | null;
	model: string;
	photo_set: string;
	word_count: number;
	source_count: number;
	sections: { section: string; title: string; items: ReportItem[] }[];
}

export interface ResearchView {
	listing_id: number;
	label: string;
	status: ResearchStatus | null;
	agents_paused: boolean;
	versions: { report_id: number; created_at: string | null; model: string }[];
	report: Report | null;
}

export function loadResearch(listingId: number, reportId: number | null, signal?: AbortSignal): Promise<ResearchView> {
	const q = reportId ? `?report_id=${reportId}` : '';
	return api<ResearchView>(`/api/listings/${listingId}/research${q}`, { signal });
}

export function researchAgain(listingId: number): Promise<{ job: { job_id: number; created: boolean }; status: ResearchStatus | null }> {
	return api(`/api/listings/${listingId}/research`, { method: 'POST' });
}
