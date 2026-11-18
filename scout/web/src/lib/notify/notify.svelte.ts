// The notifications of the person (AIR-PLAN 3.2 and 3.4). Owner: stream S4 (Files).
// load() reads GET /api/notifications. start() loads now, then each 60 s and on each return to the tab.
import { api } from '../api';

export interface NotificationItem {
	id: number;
	kind: string;
	title: string;
	body: string | null;
	link: string | null;
	created_at: string;
	read_at: string | null;
}

export const POLL_MS = 60_000;

let unread = $state(0);
let items = $state<NotificationItem[]>([]);
let timer: ReturnType<typeof setInterval> | null = null;

function onVisible(): void {
	if (document.visibilityState === 'visible') void notify.load();
}

export const notify = {
	get unread(): number {
		return unread;
	},
	get items(): NotificationItem[] {
		return items;
	},
	async load(): Promise<void> {
		try {
			const res = await api<{ items: NotificationItem[]; unread_count: number }>('/api/notifications');
			items = res.items;
			unread = res.unread_count;
		} catch {
			// Keep the last values. The next poll tries again.
		}
	},
	async markRead(ids: number[] | 'all'): Promise<void> {
		const body = ids === 'all' ? { all: true } : { ids };
		if (ids !== 'all' && ids.length === 0) return;
		try {
			const res = await api<{ unread_count: number }>('/api/notifications/read', { method: 'POST', body });
			unread = res.unread_count;
			await this.load();
		} catch {
			// The next load shows the server state.
		}
	},
	/** Load now, then each 60 s and when the tab or the window comes back. Returns the stop function. */
	start(): () => void {
		void this.load();
		if (timer === null) {
			timer = setInterval(() => void this.load(), POLL_MS);
			window.addEventListener('focus', onVisible);
			document.addEventListener('visibilitychange', onVisible);
		}
		return () => this.stop();
	},
	stop(): void {
		if (timer !== null) clearInterval(timer);
		timer = null;
		window.removeEventListener('focus', onVisible);
		document.removeEventListener('visibilitychange', onVisible);
	}
};
