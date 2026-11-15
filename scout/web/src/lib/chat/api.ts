// Calls of the Threads API. Each call goes to the app origin through lib/api.ts (CSRF token on each change).
import { api } from '../api';
import type { AiMode, Chip, EntityType, JobCard, Message, PostResult, ReadMark, StreamingReply, Thread } from './types';

export interface NewMessage {
	body: string;
	ask_scout: boolean;
	think_harder: boolean;
	client_msg_id: string;
}

export interface PinDraft {
	message_id: number;
	title: string | null;
	body: string;
	topics: string[];
	links: { type: EntityType; id: number }[] | null;
}

const base = (id: number) => `/api/threads/${id}`;
const msg = (id: number, mid: number) => `${base(id)}/messages/${mid}`;

export const chatApi = {
	threads: (archived: boolean, cursor: string | null, signal?: AbortSignal) =>
		api<{ threads: Thread[]; next_cursor: string | null }>(
			`/api/threads?archived=${archived}` + (cursor ? `&cursor=${encodeURIComponent(cursor)}` : ''),
			{ signal }
		),
	create: (title: string, subject: { entity_type: EntityType; entity_id: number } | null) =>
		api<{ thread: Thread }>('/api/threads', { method: 'POST', body: subject ? { title, subject } : { title } }),
	thread: (id: number, signal?: AbortSignal) => api<{ thread: Thread }>(base(id), { signal }),
	update: (id: number, patch: { title?: string; ai_mode?: AiMode; archived?: boolean }) =>
		api<{ thread: Thread }>(base(id), { method: 'PATCH', body: patch }),
	messages: (id: number, q: { before_id?: number; after_id?: number } = {}, signal?: AbortSignal) => {
		const p = new URLSearchParams();
		if (q.before_id !== undefined) p.set('before_id', String(q.before_id));
		if (q.after_id !== undefined) p.set('after_id', String(q.after_id));
		const s = p.toString();
		return api<{ messages: Message[]; has_more: boolean }>(`${base(id)}/messages${s ? `?${s}` : ''}`, { signal });
	},
	post: (id: number, m: NewMessage) => api<PostResult>(`${base(id)}/messages`, { method: 'POST', body: m }),
	edit: (id: number, mid: number, body: string) =>
		api<{ message: Message }>(msg(id, mid), { method: 'PATCH', body: { body } }),
	hide: (id: number, mid: number) => api<{ message: Message }>(`${msg(id, mid)}/hide`, { method: 'POST' }),
	read: (id: number, lastReadId: number) =>
		api<{ read: ReadMark }>(`${base(id)}/read`, { method: 'POST', body: { last_read_id: lastReadId } }),
	stop: (id: number, mid: number) => api<{ message: Message }>(`${msg(id, mid)}/stop`, { method: 'POST' }),
	streaming: (id: number) => api<{ replies: StreamingReply[] }>(`${base(id)}/streaming`),
	chips: (id: number, signal?: AbortSignal) => api<{ chips: Chip[]; has_more: boolean }>(`${base(id)}/chips`, { signal }),
	/** Tap a button of a proposal card. The cards of start_cloud_job have their own routes (CH-7). */
	tapCard: (id: number, mid: number, tool: string, button: string) => {
		const path =
			tool === 'start_cloud_job'
				? `${msg(id, mid)}/cloud-job/${button === 'start' ? 'start' : 'dismiss'}`
				: `${msg(id, mid)}/card/${button === 'accept' ? 'accept' : 'dismiss'}`;
		return api<unknown>(path, { method: 'POST' });
	},
	jobCard: (id: number, mid: number) => api<{ card: JobCard }>(`${msg(id, mid)}/cloud-job`),
	tapJob: (id: number, mid: number, button: 'cancel' | 'retry') =>
		api<unknown>(`${msg(id, mid)}/cloud-job/${button}`, { method: 'POST' }),
	pin: (draft: PinDraft) => api<unknown>('/api/plan/pins', { method: 'POST', body: draft })
};
