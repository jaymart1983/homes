// Calls and types of the Journal and Profile tabs (work package JRN-02).
// Each call goes to the app origin through lib/api.ts (CSRF token on each change).
import { api } from '../api';

export type Polarity = 'likes' | 'dislikes' | 'must' | 'avoid';
export type SummaryList = 'likes' | 'dislikes' | 'signals' | 'open_questions';

export interface Evidence {
	id: string;
	type: 'note' | 'submission' | 'mark' | 'entry' | 'unknown';
	record_id: number | null;
	label: string;
	scout_url: string | null;
}

export interface JournalItem {
	person_user_id: number | null;
	person: string;
	text: string;
	evidence: Evidence[];
}

export interface JournalEntry {
	entry_id: number;
	kind: 'daily' | 'weekly';
	period_key: string;
	period_start: string;
	period_end: string;
	created_at: string;
	model: string | null;
	message_id: number | null;
	thread_id: number | null;
	likes: JournalItem[];
	dislikes: JournalItem[];
	signals: JournalItem[];
	open_questions: JournalItem[];
	profile_changes: Record<'added' | 'strengthened' | 'weakened' | 'superseded' | 'conflicts', number>;
	scout_url: string;
}

export interface JournalPage {
	entries: JournalEntry[];
	next_offset: number | null;
	thread_id: number | null;
}

export interface ProfileItem {
	preference_id: number;
	person_user_id: number | null;
	person: string;
	topic: string;
	topic_label: string;
	statement: string;
	polarity: Polarity;
	strength: number;
	locked: boolean;
	status: 'active' | 'superseded' | 'rejected';
	source: 'journal' | 'person';
	journal_entry_id: number | null;
	evidence: Evidence[];
	first_seen_at: string;
	last_seen_at: string;
	updated_at: string;
	changed_by: string | null;
}

export interface ProfilePage {
	items: ProfileItem[];
	truncated: boolean;
	persons: { id: number; name: string }[];
	topics: { key: string; label: string }[];
	viewer_id: number;
}

export interface ItemDraft {
	statement: string;
	topic: string;
	polarity: Polarity;
	strength: number;
	person_user_id: number | null;
}

export interface ChangeResult {
	item: ProfileItem;
	change_set_id: number | null;
	changed: boolean;
}

export interface SuggestionDraft {
	saved_search_id: number;
	where_visible: 'interior' | 'exterior' | 'view' | 'any';
	label?: string;
	definition?: string;
	importance?: 'must' | 'nice';
}

export const POLARITY_LABEL: Record<Polarity, string> = {
	likes: 'Likes',
	dislikes: 'Dislikes',
	must: 'Must have',
	avoid: 'Avoid'
};

export const LIST_LABEL: Record<SummaryList, string> = {
	likes: 'Likes',
	dislikes: 'Dislikes',
	signals: 'Signals',
	open_questions: 'Open questions'
};

export const SUMMARY_LISTS: SummaryList[] = ['likes', 'dislikes', 'signals', 'open_questions'];

/** Return the app path of a Scout URL from the server, or null. A URL of another form gives null. */
export function appPath(url: string | null): string | null {
	if (!url) return null;
	try {
		const u = new URL(url);
		if (u.protocol !== 'https:' && u.protocol !== 'http:') return null;
		if (!u.pathname.startsWith('/') || u.pathname.startsWith('//')) return null;
		return u.pathname + u.search;
	} catch {
		return null;
	}
}

export const profileApi = {
	journal: (offset = 0, kind: '' | 'daily' | 'weekly' = '', signal?: AbortSignal) =>
		api<JournalPage>(`/api/journal?offset=${offset}${kind ? `&kind=${kind}` : ''}`, { signal }),
	profile: (state: 'active' | 'rejected' = 'active', signal?: AbortSignal) =>
		api<ProfilePage>(`/api/profile?state=${state}`, { signal }),
	add: (draft: ItemDraft) => api<ChangeResult>('/api/profile/items', { method: 'POST', body: draft }),
	edit: (id: number, changes: Partial<ItemDraft>) =>
		api<ChangeResult>(`/api/profile/items/${id}`, { method: 'PATCH', body: changes }),
	action: (id: number, action: 'lock' | 'unlock' | 'reject' | 'restore') =>
		api<ChangeResult>(`/api/profile/items/${id}/${action}`, { method: 'POST' }),
	undo: (changeSetId: number) =>
		api<{ change_set_id: number; restored: number; items: ProfileItem[] }>(`/api/profile/changes/${changeSetId}/undo`, {
			method: 'POST'
		}),
	suggestCriterion: (id: number, draft: SuggestionDraft) =>
		api<{ review_item_id: number; created: boolean }>(`/api/profile/items/${id}/criterion-suggestion`, {
			method: 'POST',
			body: draft
		}),
	pin: (messageId: number, title: string, stance: 'likes' | 'dislikes' | null, kind: 'opinion' | 'question') =>
		api<{ note: { note_id: number } }>('/api/plan/pins', {
			method: 'POST',
			body: { message_id: messageId, title: title.slice(0, 120), stance, kind }
		})
};
