// Types of the AiR API (AIR-PLAN section 3.5). Owner: stream S3 (AiR).

export type RefType = 'listing' | 'file' | 'run' | 'place' | 'event';

export interface AirRef {
	type: RefType;
	id: number;
	label: string | null;
}

export interface AirAction {
	label: string;
	reply: string;
}

export type MsgRole = 'user' | 'air' | 'event';
export type MsgState = 'streaming' | 'done' | 'failed' | 'cap_reached' | 'stopped';

export interface Msg {
	id: number;
	role: MsgRole;
	author_user_id: number | null;
	body: string;
	state: MsgState;
	refs: AirRef[];
	/** Quick-reply buttons of an AiR reply. A click sends the reply text. */
	actions?: AirAction[];
	created_at: string;
}

export type RunState = 'queued' | 'running' | 'done' | 'failed' | 'cancelled' | 'cap_reached';

export interface Run {
	id: number;
	kind: string;
	task: string;
	state: RunState;
	progress: { done: number; total: number };
	estimate_usd: number;
	spent_usd: number;
	file_id: number | null;
	error: string | null;
	created_at?: string | null;
	finished_at?: string | null;
}

export interface Spend {
	cap_usd: number;
	spent_usd: number;
	reserved_usd: number;
	period_start: string;
	resets_on: string;
	paused: boolean;
}

export interface Thread {
	id: number;
	kind: 'main' | 'file';
	file_id: number | null;
}

export interface ThreadView {
	thread: Thread;
	messages: Msg[];
	runs: Run[];
	spend: Spend;
}

/** The state of a thread for its chat bubble and the File window (owner, 2026-11-18). */
export interface AirState {
	/** The thread loaded. The reply count means nothing before. */
	ready: boolean;
	/** A reply streams or a research run is active. The mascot shows its thinking animation. */
	busy: boolean;
	/** The number of finished replies. A new reply while the chat is closed gives the unread dot. */
	replies: number;
	/** The research status line, for example "Researching · Photo review 1/4". Empty when no run is active. */
	runLine: string;
	/** The cost of the active runs so far, in USD. */
	runCost: number;
	/** The spend line, for example "$12.30 this month", and its tooltip. Empty before the thread loads. */
	spend: string;
	spendTitle: string;
}
