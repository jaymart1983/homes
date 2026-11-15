// Types of the Threads API and the event stream (scout/scout/api/threads.py, scout/scout/api/events.py, CH-8).
// Message text is data from a person or from the AI. The views show it as text only.

export type EntityType = 'area' | 'listing' | 'place' | 'event';
export type AiMode = 'mention' | 'every' | 'off';
export type MessageKind = 'text' | 'proposal' | 'job_status' | 'job_result' | 'system';
export type MessageState = 'pending' | 'streaming' | 'done' | 'stopped' | 'failed';
export type ProposalState = 'open' | 'done' | 'dismissed' | 'failed' | 'expired';

export interface Ref {
	entity_type: EntityType;
	entity_id: number;
	name: string | null;
}

export interface CardButton {
	id: string;
	label: string;
}

export interface Proposal {
	tool: string;
	args: Record<string, unknown>;
	buttons?: CardButton[];
	result?: Record<string, unknown>;
}

export interface Message {
	message_id: number;
	thread_id: number;
	author_kind: 'person' | 'ai' | 'system';
	author_user_id: number | null;
	author: string;
	kind: MessageKind;
	body: string;
	hidden: boolean;
	asks_ai: boolean;
	think_harder: boolean;
	reply_to_id: number | null;
	refs: Ref[];
	proposal: Proposal | null;
	proposal_state: ProposalState | null;
	job_id: number | null;
	state: MessageState;
	model: string | null;
	client_msg_id: string | null;
	created_at: string;
	edited_at: string | null;
	can_edit?: boolean;
}

export interface ReadMark {
	user_id: number;
	person: string;
	last_read_id: number;
	updated_at: string;
}

export interface Thread {
	thread_id: number;
	kind: 'chat' | 'journal';
	title: string;
	ai_mode: AiMode;
	subject: Ref | null;
	created_by: number | null;
	created_by_name: string | null;
	created_at: string;
	last_message_at: string | null;
	archived: boolean;
	unread_count: number;
	last_message: { message_id: number; author: string; author_kind: string; kind: string; preview: string; created_at: string } | null;
	read_marks: ReadMark[];
}

export interface StreamingReply {
	message_id: number;
	body: string;
	next_seq: number;
}

export interface Chip {
	entity_type: EntityType;
	entity_id: number;
	name: string | null;
	slug: string | null;
	messages: number;
	point: { lat: number; lon: number } | null;
}

export interface JobCard {
	message_id: number;
	thread_id: number;
	job_id: number;
	kind: string;
	listing_id: number | null;
	job_state: string;
	text: string;
	buttons: CardButton[];
	session_url?: string | null;
}

export interface PostResult {
	message: Message;
	duplicate: boolean;
	ai_turn: { queued: boolean; job_id: number | null; joined: boolean };
}

export interface DeltaEvent {
	thread_id: number;
	message_id: number;
	seq: number;
	text: string;
}
