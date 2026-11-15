// Event stream client of the shared chat (GET /api/events, work package CH-3).
// The browser EventSource sends the session cookie to the app origin and connects again with Last-Event-ID.
// When the browser stops (an HTTP error closes the EventSource), this module connects again with a wait.
// Event data is data. A view shows it as text.
import { api } from '../api';
import { backoffMs } from './stream';

export const EVENT_NAMES = ['ready', 'chat.message', 'chat.delta', 'chat.done', 'chat.read', 'chat.job', 'plan.note', 'chat.resync'] as const;
export type EventName = (typeof EVENT_NAMES)[number];
export type LinkState = 'connecting' | 'open' | 'waiting';

export interface EventHandlers {
	onevent: (name: EventName, data: Record<string, unknown>) => void;
	onstate?: (state: LinkState) => void;
}

export interface EventLink {
	close(): void;
}

/** Open the event stream. threadId is the thread that the page shows, or null for the thread list. */
export function openEvents(threadId: number | null, handlers: EventHandlers): EventLink {
	let source: EventSource | null = null;
	let closed = false;
	let lastId = '';
	let attempt = 0;
	let timer: ReturnType<typeof setTimeout> | null = null;

	function url(): string {
		const q = new URLSearchParams();
		if (threadId !== null) q.set('thread', String(threadId));
		// The browser sends Last-Event-ID only when it connects again itself. A new EventSource needs the query.
		if (/^[0-9]{1,18}$/.test(lastId)) q.set('last_event_id', lastId);
		const s = q.toString();
		return '/api/events' + (s ? `?${s}` : '');
	}

	function connect(): void {
		if (closed) return;
		handlers.onstate?.('connecting');
		const es = new EventSource(url());
		source = es;
		es.onopen = () => {
			attempt = 0;
			handlers.onstate?.('open');
		};
		for (const name of EVENT_NAMES) {
			es.addEventListener(name, (e) => {
				if (closed || source !== es) return;
				const ev = e as MessageEvent<string>;
				if (ev.lastEventId) lastId = ev.lastEventId;
				let data: unknown;
				try {
					data = JSON.parse(ev.data);
				} catch {
					return;
				}
				if (data && typeof data === 'object') handlers.onevent(name, data as Record<string, unknown>);
			});
		}
		es.onerror = () => {
			if (closed || source !== es) return;
			if (es.readyState !== EventSource.CLOSED) {
				// The browser connects again itself.
				handlers.onstate?.('connecting');
				return;
			}
			es.close();
			source = null;
			handlers.onstate?.('waiting');
			const wait = backoffMs(attempt++);
			timer = setTimeout(async () => {
				timer = null;
				// A 401 here shows the login view (lib/api.ts tells the session store).
				try {
					await api('/api/auth/me');
				} catch {
					// The next connect fails too. The wait grows.
				}
				connect();
			}, wait);
		};
	}

	connect();
	return {
		close() {
			closed = true;
			if (timer) clearTimeout(timer);
			source?.close();
			source = null;
		}
	};
}
