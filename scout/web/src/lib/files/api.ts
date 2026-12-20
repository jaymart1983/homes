// Files API (AIR-PLAN 3.4). Types and calls of /api/files, /api/users and /api/notifications.
import { api, ApiError, checkRestart, csrfToken, RestartError } from '../api';

export type FileKind = 'house' | 'neighborhood' | 'research' | 'note';
export const FILE_KINDS: FileKind[] = ['house', 'neighborhood', 'research', 'note'];
export const KIND_LABEL: Record<FileKind, string> = {
	house: 'House',
	neighborhood: 'Neighborhood',
	research: 'Research',
	note: 'Note'
};
export const MAX_TITLE = 120;

export interface ReviewRef {
	id: number;
	state: 'open' | 'done';
	reviewer_user_id: number;
	requested_by: number;
}

export interface Review extends ReviewRef {
	note: string | null;
	created_at: string;
	done_at: string | null;
}

export interface FileTile {
	id: number;
	title: string;
	kind: FileKind;
	listing_id: number | null;
	saved_area_id: number | null;
	excerpt: string;
	created_by: string;
	updated_by: string;
	status: 'active' | 'archived';
	version: number;
	updated_at: string;
	review: ReviewRef | null;
	unread: boolean;
	/** The time of the visit to the place of the File. Null: not visited. Absent: the server has no visit field. */
	visited_at?: string | null;
	/** The listings of the File: its own listing, then the listing chips of its text. Absent on an older server. */
	listing_ids?: number[];
	/** The executive summary of the File (owner, 2026-11-18). Empty: none yet. Absent on an older server. */
	summary_md?: string;
	/** A research run of the File finished after the last open of this person (owner, 2026-11-18). */
	research_new?: boolean;
	owner_user_id?: number | null;
	owner_name?: string | null;
	access?: 'owner' | 'edit' | 'view';
	mine?: boolean;
}

export interface FileDoc {
	id: number;
	title: string;
	kind: FileKind;
	listing_id: number | null;
	saved_area_id: number | null;
	body_md: string;
	created_by: string;
	updated_by: string;
	updated_by_name: string | null;
	status: 'active' | 'archived';
	version: number;
	updated_at: string;
	/** See FileTile.visited_at. */
	visited_at?: string | null;
	/** See FileTile.summary_md. */
	summary_md?: string;
	owner_user_id?: number | null;
	owner_name?: string | null;
	access?: 'owner' | 'edit' | 'view';
	mine?: boolean;
}

export interface FileNote {
	author_user_id: number;
	body: string;
	updated_at: string;
}

export interface FileComment {
	id: number;
	review_id: number | null;
	author_user_id: number;
	body: string;
	created_at: string;
}

export interface FileDetail {
	file: FileDoc;
	notes: FileNote[];
	note_blocks?: NoteBlock[];
	review: Review | null;
	comments: FileComment[];
	refs?: FileRef[];
	run?: FileRun | null;
}

export interface Person {
	id: number;
	display_name: string;
}

/** The answer of a PATCH with a stale version: the current state on the server. */
export interface Conflict {
	version: number;
	title: string;
	body_md: string;
	updated_by_name: string | null;
}

export class ConflictError extends Error {
	current: Conflict;
	constructor(current: Conflict) {
		super('Another person changed the File.');
		this.current = current;
	}
}

export function listFiles(q = '', scope: 'all' | 'mine' | 'shared' = 'all'): Promise<{ files: FileTile[] }> {
	const params = new URLSearchParams();
	if (q.trim()) params.set('q', q.trim());
	if (scope !== 'all') params.set('scope', scope);
	const qs = params.toString();
	return api<{ files: FileTile[] }>(`/api/files${qs ? `?${qs}` : ''}`);
}

export function getFile(id: number): Promise<FileDetail> {
	return api<FileDetail>(`/api/files/${id}`);
}

/** A record chip in a File text, with its label (listing address, place name, event title). */
export interface FileRef {
	type: 'listing' | 'place' | 'event';
	id: number;
	label: string | null;
}

/** The newest AiR run that writes a File. */
export interface FileRun {
	id: number;
	kind: string;
	state: 'queued' | 'running' | 'done' | 'failed' | 'cancelled' | 'cap_reached';
	progress: { done: number; total: number };
}

/** The live state of a File while AiR writes it. body_md and refs are null when the version is not newer than since. */
export interface FileLive {
	version: number;
	title: string;
	body_md: string | null;
	refs: FileRef[] | null;
	run: FileRun | null;
	/** The executive summary now. Absent on an older server. */
	summary_md?: string;
}

export function getFileLive(id: number, since: number): Promise<FileLive> {
	return api<FileLive>(`/api/files/${id}/live?since=${since}`);
}

/** The record that a File links to. One key only. */
export type FileLink = { listing_id: number } | { saved_area_id: number } | { place_id: number } | { area_id: number };

export function createFile(title: string, kind: FileKind, extra: Partial<Record<'listing_id' | 'saved_area_id' | 'place_id' | 'area_id', number>> = {}): Promise<{ file: FileDoc }> {
	return api<{ file: FileDoc }>('/api/files', { method: 'POST', body: { title, kind, ...extra } });
}

/** Return the newest File of a record, or null. */
export async function fileFor(link: FileLink): Promise<FileTile | null> {
	const [key, value] = Object.entries(link)[0] as [string, number];
	const r = await api<{ files: FileTile[] }>(`/api/files?${key}=${encodeURIComponent(String(value))}`);
	return r.files[0] ?? null;
}

/** Save the title and the text. Throws ConflictError on HTTP 409. */
export async function patchFile(
	id: number,
	body: { version: number; title?: string; body_md?: string; status?: 'active' | 'archived' }
): Promise<{ version: number; updated_at: string }> {
	const res = await fetch(`/api/files/${id}`, {
		method: 'PATCH',
		headers: { Accept: 'application/json', 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken() },
		body: JSON.stringify(body),
		credentials: 'same-origin'
	}).catch(() => {
		throw new RestartError(0);
	});
	const data = await res.json().catch(() => null);
	// A save never tries again. The editor keeps the text.
	checkRestart(res, data);
	if (res.status === 409 && data) throw new ConflictError(data as Conflict);
	if (!res.ok) {
		const detail = data && typeof data.detail === 'string' ? data.detail : `The request failed with status ${res.status}.`;
		throw new ApiError(res.status, detail);
	}
	return data as { version: number; updated_at: string };
}

/** Mark the File visited or not visited: PATCH /api/files/<id> with {"visited": true|false}. */
export function setVisited(id: number, visited: boolean): Promise<unknown> {
	return api<unknown>(`/api/files/${id}`, { method: 'PATCH', body: { visited } });
}

/** True when the server sends the visit field of a File. The UI hides the visit badge when it does not. */
export function hasVisit(f: { visited_at?: string | null } | null | undefined): f is { visited_at: string | null } {
	return !!f && (f.visited_at === null || typeof f.visited_at === 'string');
}

export function deleteFile(id: number): Promise<void> {
	return api<void>(`/api/files/${id}`, { method: 'DELETE' });
}

export function putNote(id: number, body: string): Promise<{ updated_at: string }> {
	return api<{ updated_at: string }>(`/api/files/${id}/notes/mine`, { method: 'PUT', body: { body } });
}

export function requestReview(id: number, reviewer: number, note = ''): Promise<{ review: Review }> {
	return api<{ review: Review }>(`/api/files/${id}/review`, {
		method: 'POST',
		body: { reviewer_user_id: reviewer, note: note.trim() || null }
	});
}

export function finishReview(id: number): Promise<{ review: Review }> {
	return api<{ review: Review }>(`/api/files/${id}/review/done`, { method: 'POST' });
}

export function addComment(id: number, body: string): Promise<{ comment: FileComment }> {
	return api<{ comment: FileComment }>(`/api/files/${id}/comments`, { method: 'POST', body: { body } });
}

export function listUsers(): Promise<{ users: Person[] }> {
	return api<{ users: Person[] }>('/api/users');
}

// Notes as blocks (round 4) ---------------------------------------------------------------------------

/** One block of the shared Notes. A person changes only his or her own blocks. */
export interface NoteBlock {
	id: number;
	/** Null for a block of AiR or AiF. */
	author_user_id: number | null;
	actor: 'user' | 'air' | 'aif';
	seq: number;
	body: string;
	updated_at: string;
}

export function addNoteBlock(id: number, body: string): Promise<{ block: NoteBlock }> {
	return api<{ block: NoteBlock }>(`/api/files/${id}/notes/blocks`, { method: 'POST', body: { body } });
}

/** Change an own block. An empty text deletes it (block null). */
export function putNoteBlock(id: number, blockId: number, body: string): Promise<{ block: NoteBlock | null }> {
	return api<{ block: NoteBlock | null }>(`/api/files/${id}/notes/blocks/${blockId}`, { method: 'PUT', body: { body } });
}
