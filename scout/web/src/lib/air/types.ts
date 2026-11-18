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
