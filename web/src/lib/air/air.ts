// AiR API calls and the live event connection (AIR-PLAN section 3.5). Owner: stream S3 (AiR).
// The connection uses EventSource. After repeated errors, or with no EventSource, it polls the messages.
import { api, ApiError, checkRestart, RestartError } from '../api';
import type { MapScope } from '../scope/scope.svelte';
import { backoffMs } from './stream';
import type { Msg, Run, Spend, ThreadView } from './types';

export function loadThread(fileId?: number): Promise<ThreadView> {
	const q = fileId ? `?file_id=${encodeURIComponent(String(fileId))}` : '';
	return api<ThreadView>(`/api/air/thread${q}`);
}

export interface SendOk {
	ok: true;
	message: Msg;
	reply_id: number;
}

export interface SendCap {
	ok: false;
	spend: Spend | null;
	message: Msg | null;
}

/**
 * Send one message. A 402 answer gives { ok: false } with the spend. Other errors throw.
 * A send never tries again (a second try can post the message two times). A server restart throws RestartError.
 */
export async function sendMessage(threadId: number, text: string, scope: MapScope, clientId: string): Promise<SendOk | SendCap> {
	const res = await fetch(`/api/air/threads/${threadId}/messages`, {
		method: 'POST',
		credentials: 'same-origin',
		headers: { Accept: 'application/json', 'Content-Type': 'application/json', 'X-CSRF-Token': csrf() },
		body: JSON.stringify({ text, scope, client_id: clientId })
	}).catch(() => {
		throw new RestartError(0);
	});
	let body: Record<string, unknown> | null;
	try {
		body = (await res.json()) as Record<string, unknown>;
	} catch {
		body = null;
	}
	checkRestart(res, body);
	if (res.status === 402) {
		return { ok: false, spend: (body?.spend as Spend) ?? null, message: (body?.message as Msg) ?? null };
	}
	if (!res.ok) {
		const detail = body && typeof body.detail === 'string' ? body.detail : `The request failed with status ${res.status}.`;
		throw new ApiError(res.status, detail);
	}
	return { ok: true, message: body!.message as Msg, reply_id: Number(body!.reply_id) };
}

function csrf(): string {
	for (const part of document.cookie.split(';')) {
		const [name, ...rest] = part.trim().split('=');
		if (name === '__Host-scout_csrf') return decodeURIComponent(rest.join('='));
	}
	return '';
}

export async function messagesAfter(threadId: number, after: number): Promise<Msg[]> {
	const r = await api<{ messages: Msg[] }>(`/api/air/threads/${threadId}/messages?after=${after}`);
	return r.messages ?? [];
}

export async function clearThread(threadId: number): Promise<void> {
	await api<null>(`/api/air/threads/${threadId}/clear`, { method: 'POST' });
}

/** Stop the AiR turn of the thread. Return the replies that stopped. */
export async function stopTurn(threadId: number): Promise<Msg[]> {
	const r = await api<{ messages: Msg[] }>(`/api/air/threads/${threadId}/stop`, { method: 'POST' });
	return r.messages ?? [];
}

export interface Reverted {
	/** Ids of the messages that left the thread. */
	hidden: number[];
	/** Text of the user message that left the thread. */
	text: string | null;
}

/** Undo the last exchange: the last user message and each message after it leave the view and the context. */
export async function revertLast(threadId: number): Promise<Reverted> {
	const r = await api<Reverted>(`/api/air/threads/${threadId}/revert`, { method: 'POST' });
	return { hidden: r.hidden ?? [], text: r.text ?? null };
}

export async function getRun(runId: number): Promise<Run> {
	return (await api<{ run: Run }>(`/api/air/runs/${runId}`)).run;
}

export async function cancelRun(runId: number): Promise<Run> {
	return (await api<{ run: Run }>(`/api/air/runs/${runId}/cancel`, { method: 'POST' })).run;
}

export function getSpend(): Promise<Spend> {
	return api<Spend>('/api/air/spend');
}

// Live events --------------------------------------------------------------------------------------

export interface Handlers {
	delta(replyId: number, seq: number, text: string): void;
	message(msg: Msg): void;
	run(run: Run): void;
	/** open: the thread opens the File at once. aif: it also opens the AiF thread of the File. */
	file(fileId: number, title: string, open: boolean, aif: boolean): void;
	spend(spend: Spend): void;
	/** AiR or AiF saved a Saved Area. */
	area?(areaId: number, name: string): void;
	/** AiR or AiF changed a favorite. */
	marks?(): void;
	/** The highest message id that the view has. The poll fallback asks for later messages. */
	lastId(): number;
}

const POLL_MS = 4000;
const MAX_ERRORS = 4;

/** Open the live events of one thread. Return the function that closes them. */
export function connect(threadId: number, h: Handlers): () => void {
	let closed = false;
	let es: EventSource | null = null;
	let errors = 0;
	let timer: ReturnType<typeof setTimeout> | null = null;
	let polling = false;

	const parse = (e: MessageEvent): Record<string, unknown> | null => {
		try {
			return JSON.parse(String(e.data)) as Record<string, unknown>;
		} catch {
			return null;
		}
	};

	function poll(): void {
		if (closed) return;
		polling = true;
		messagesAfter(threadId, h.lastId())
			.then((list) => {
				list.forEach((m) => h.message(m));
				// The server answers again (for example after a restart): go back to the live events.
				if (typeof EventSource !== 'undefined' && !closed) {
					polling = false;
					errors = 0;
					open();
				}
			})
			.catch(() => undefined)
			.finally(() => {
				if (!closed && polling) timer = setTimeout(poll, POLL_MS);
			});
	}

	function open(): void {
		if (closed) return;
		if (typeof EventSource === 'undefined') {
			poll();
			return;
		}
		es = new EventSource(`/api/air/threads/${threadId}/events`, { withCredentials: true });
		es.addEventListener('ready', () => {
			errors = 0;
		});
		es.addEventListener('delta', (e) => {
			const d = parse(e as MessageEvent);
			if (d) h.delta(Number(d.reply_id), Number(d.seq), String(d.text ?? ''));
		});
		es.addEventListener('message', (e) => {
			const d = parse(e as MessageEvent);
			if (d && d.message) h.message(d.message as Msg);
		});
		es.addEventListener('run', (e) => {
			const d = parse(e as MessageEvent);
			if (d && d.run) h.run(d.run as Run);
		});
		es.addEventListener('file', (e) => {
			const d = parse(e as MessageEvent);
			if (d) h.file(Number(d.file_id), String(d.title ?? ''), d.open === true, d.aif === true);
		});
		es.addEventListener('area', (e) => {
			const d = parse(e as MessageEvent);
			if (d && Number(d.area_id) > 0) h.area?.(Number(d.area_id), String(d.name ?? ''));
		});
		es.addEventListener('marks', () => h.marks?.());
		es.addEventListener('spend', (e) => {
			const d = parse(e as MessageEvent);
			if (d && d.spend) h.spend(d.spend as Spend);
		});
		es.onerror = () => {
			errors += 1;
			es?.close();
			es = null;
			if (closed) return;
			if (errors >= MAX_ERRORS) {
				if (!polling) poll();
				return;
			}
			// Load the missed messages, then connect again after a wait.
			messagesAfter(threadId, h.lastId())
				.then((list) => list.forEach((m) => h.message(m)))
				.catch(() => undefined);
			timer = setTimeout(open, backoffMs(errors - 1));
		};
	}

	open();
	return () => {
		closed = true;
		es?.close();
		es = null;
		if (timer) clearTimeout(timer);
	};
}
