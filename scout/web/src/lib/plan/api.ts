// Calls of the Plan API. Each call goes to the app origin through lib/api.ts (CSRF token on each change).
import { api } from '../api';
import type {
	Disagreement,
	NoteDraft,
	NoteFilters,
	NotesPage,
	PlanContext,
	PlanMeta,
	PlanNote,
	EntityType
} from './types';

/** Build the query of the notes list from the filters. Empty filters are left out. */
export function notesQuery(f: NoteFilters, cursor: string | null = null): string {
	const q = new URLSearchParams();
	if (f.text.trim()) q.set('text', f.text.trim());
	if (f.area) q.set('area', f.area);
	if (f.topic) q.set('topic', f.topic);
	if (f.author) q.set('author', f.author);
	if (f.client) q.set('client', f.client);
	if (f.stance) q.set('stance', f.stance);
	if (f.kind) q.set('kind', f.kind);
	if (f.state !== 'active') q.set('state', f.state);
	if (cursor) q.set('cursor', cursor);
	const s = q.toString();
	return s ? `?${s}` : '';
}

export const planApi = {
	meta: (signal?: AbortSignal) => api<PlanMeta>('/api/plan/meta', { signal }),
	notes: (f: NoteFilters, cursor: string | null, signal?: AbortSignal) =>
		api<NotesPage>(`/api/plan/notes${notesQuery(f, cursor)}`, { signal }),
	note: (id: number, signal?: AbortSignal) => api<{ note: PlanNote }>(`/api/plan/notes/${id}`, { signal }),
	disagreements: (signal?: AbortSignal) =>
		api<{ disagreements: Disagreement[]; notes: PlanNote[] }>('/api/plan/disagreements', { signal }),
	context: (type: EntityType, id: number, signal?: AbortSignal) =>
		api<PlanContext>(`/api/plan/context?${type}=${encodeURIComponent(String(id))}`, { signal }),
	add: (draft: NoteDraft) => api<{ note: PlanNote }>('/api/plan/notes', { method: 'POST', body: draft }),
	replace: (id: number, draft: NoteDraft) =>
		api<{ note: PlanNote }>(`/api/plan/notes/${id}/replace`, { method: 'POST', body: draft }),
	archive: (id: number) => api<{ note: PlanNote }>(`/api/plan/notes/${id}/archive`, { method: 'POST' }),
	restore: (id: number) => api<{ note: PlanNote }>(`/api/plan/notes/${id}/restore`, { method: 'POST' })
};

export const STANCE_LABEL: Record<string, string> = {
	likes: 'Likes',
	dislikes: 'Dislikes',
	mixed: 'Mixed',
	neutral: 'Neutral'
};

export const KIND_LABEL: Record<string, string> = {
	opinion: 'Opinion',
	fact: 'Fact',
	decision: 'Decision',
	question: 'Question',
	criterion: 'Criterion',
	session_summary: 'Session summary',
	feedback: 'Feedback'
};

/** The map URL that shows one note pin (section 7.5 form: c=<lat>,<lon>,<zoom> and sel=<type>:<id>). */
export function mapHref(note: { note_id: number; map_point: { lat: number; lon: number } | null }): string | null {
	if (!note.map_point) return null;
	const { lat, lon } = note.map_point;
	return `/?c=${lat.toFixed(5)},${lon.toFixed(5)},15&layers=plan_notes&sel=note:${note.note_id}`;
}

/** Read the map focus of a URL: the center, the zoom and an optional note id. Bad values give null. */
export function parseMapFocus(url: { searchParams: { get(name: string): string | null } }): { center: [number, number]; zoom: number; noteId: number | null } | null {
	const c = url.searchParams.get('c');
	if (!c) return null;
	const parts = c.split(',').map(Number);
	if (parts.length !== 3 || parts.some((n) => !Number.isFinite(n))) return null;
	const [lat, lon, zoom] = parts;
	if (lat < -90 || lat > 90 || lon < -180 || lon > 180 || zoom < 0 || zoom > 22) return null;
	const sel = url.searchParams.get('sel') ?? '';
	const m = /^note:([1-9][0-9]{0,15})$/.exec(sel);
	return { center: [lon, lat], zoom, noteId: m ? Number(m[1]) : null };
}
