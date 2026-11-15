// Types of the Plan API (scout/scout/api/plan.py, work package CH-9).
// Note text is data from a person or an AI client. The views show it as plain text only.

export type EntityType = 'area' | 'listing' | 'place' | 'event';
export type Stance = 'likes' | 'dislikes' | 'mixed' | 'neutral';

export interface NoteLink {
	type: EntityType;
	id: number;
	name: string | null;
}

export interface MapPoint {
	lat: number;
	lon: number;
	source: string;
}

export interface PlanNote {
	note_id: number;
	person: string;
	author_user_id: number;
	client: string;
	client_label: string;
	origin: 'typed' | 'pinned_message' | 'ai_saved';
	ai_saved: boolean;
	kind: string;
	stance: Stance | null;
	title: string;
	note_text: string;
	topics: string[];
	subject_kind: string | null;
	subject_name: string | null;
	links: NoteLink[];
	status: 'active' | 'superseded' | 'archived';
	replaces_note_id: number | null;
	created_at: string;
	updated_at: string;
	date: string;
	summary_line: string;
	can_replace: boolean;
	map_point: MapPoint | null;
	point?: { lat: number; lon: number };
	pinned_text?: string;
	has_more_text?: boolean;
}

export interface NotesPage {
	notes: PlanNote[];
	next_cursor: string | null;
}

export interface PlanMeta {
	viewer_id: number;
	topics: { key: string; label: string }[];
	persons: { id: number; display_name: string; active: boolean }[];
	clients: { key: string; label: string }[];
	kinds: string[];
	stances: Stance[];
	subject_kinds: string[];
}

export interface Disagreement {
	link: NoteLink;
	likes_note_ids: number[];
	dislikes_note_ids: number[];
	summary: string;
}

export interface ContextNote {
	note_id: number;
	person: string;
	client: string;
	client_label: string;
	kind: string;
	stance: Stance | null;
	topics: string[];
	summary_line: string;
	note_text: string;
	why_matched: string;
	score: number | null;
	rank: number;
	subject_name?: string;
}

export interface PlanContext {
	subject: Record<string, unknown> | null;
	you_are: string | null;
	other_person: string | null;
	notes_from_other_person: ContextNote[];
	notes_from_you: ContextNote[];
	household_criteria: ContextNote[];
	disagreements: { link: NoteLink; summary: string; note_ids: number[] }[];
	notes_matched: number;
}

export interface NoteDraft {
	title: string;
	body: string;
	kind: string;
	stance: Stance | null;
	topics: string[];
	links: { type: EntityType; id: number }[];
	subject_kind: string | null;
	subject_name: string | null;
}

/** Properties of one pin of the "Plan notes" map layer. */
export interface PinProps {
	note_id: number;
	title: string;
	person: string;
	author_user_id: number;
	client: string;
	client_label: string;
	ai_saved: boolean;
	kind: string;
	stance: Stance | null;
	date: string;
	pin_source: string;
	pin_name: string | null;
	link_count: number;
}

/** The filters of the Notes tab (subsystem-shared-chat.md 7.3). An empty string means "all". */
export interface NoteFilters {
	text: string;
	area: string;
	topic: string;
	author: string;
	client: string;
	stance: string;
	kind: string;
	state: 'active' | 'archived';
}

export const EMPTY_FILTERS: NoteFilters = {
	text: '',
	area: '',
	topic: '',
	author: '',
	client: '',
	stance: '',
	kind: '',
	state: 'active'
};

/** One area of /api/areas for the area filter and the link picker. */
export interface AreaOption {
	id: number;
	slug: string;
	name: string;
	kind: string;
	region: string;
}
