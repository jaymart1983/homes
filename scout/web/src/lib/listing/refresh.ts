/**
 * Listing detail refresh (2026-11-18). When a person opens a listing, the panel asks the server for one
 * refresh. The server queues it only when the listing needs it (no detail, few photos, old detail, or a
 * price or status change), at most one each 24 hours. While the refresh waits, the panel polls its state.
 * The result is true when the refresh is done, so the panel loads the listing again.
 */
import { api } from '../api';

export interface RefreshState {
	listing_id: number;
	state: 'queued' | 'done' | 'error' | 'skipped' | null;
	queued_now?: boolean;
}

const POLL_MS = 4000;
const WAIT_MS = 180_000;

function pause(ms: number, signal: AbortSignal): Promise<void> {
	return new Promise((resolve, reject) => {
		const t = setTimeout(resolve, ms);
		signal.addEventListener('abort', () => {
			clearTimeout(t);
			reject(new DOMException('aborted', 'AbortError'));
		});
	});
}

/** Ask for a refresh and wait for its end. onbusy(true) runs while the refresh waits. Errors give false. */
export async function watchRefresh(
	listingId: number,
	signal: AbortSignal,
	onbusy: (busy: boolean) => void
): Promise<boolean> {
	try {
		let s = await api<RefreshState>(`/api/listings/${listingId}/refresh`, { method: 'POST', signal });
		if (s.state !== 'queued') return false;
		onbusy(true);
		const until = Date.now() + WAIT_MS;
		while (s.state === 'queued' && Date.now() < until) {
			await pause(POLL_MS, signal);
			s = await api<RefreshState>(`/api/listings/${listingId}/refresh`, { signal });
		}
		return s.state === 'done';
	} catch {
		return false;
	} finally {
		if (!signal.aborted) onbusy(false);
	}
}
