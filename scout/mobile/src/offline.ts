// Logic of the local error page www/offline.html (server.errorPath in capacitor.config.ts).
// Capacitor shows the page when the web view cannot load https://app.scoutguide.net.
// The page checks the server again and again. When the server answers, the page opens the app again.
// The hash RESTORE_HASH tells the shell script to open the last view (resume.ts).
import { APP_ORIGIN } from './links.ts';

export const PROBE_URL = `${APP_ORIGIN}/healthz`;
export const RESTORE_HASH = '#shell-restore';
export const RETURN_URL = `${APP_ORIGIN}/${RESTORE_HASH}`;
/** Wait times between checks, in milliseconds. The last value repeats. */
export const RETRY_DELAYS_MS: readonly number[] = [2000, 4000, 8000, 15000, 30000];
export const PROBE_TIMEOUT_MS = 8000;
/** A new load of this page in this time after a return to the app continues the back-off. */
export const BOUNCE_WINDOW_MS = 120000;

export function retryDelay(attempt: number): number {
	const i = Math.max(0, Math.min(attempt, RETRY_DELAYS_MS.length - 1));
	return RETRY_DELAYS_MS[i] ?? 30000;
}

export interface OfflineDeps {
	/** Resolve true if the server answered. Never reject. */
	probe(): Promise<boolean>;
	/** Open the app again. */
	leave(url: string): void;
	schedule(fn: () => void, ms: number): number;
	cancel(id: number): void;
	isVisible(): boolean;
	isOnline(): boolean;
	status(text: string): void;
	/** Record the attempt count immediately before the page opens the app again. Optional. */
	onLeave?(attempt: number): void;
}

/**
 * Give the first attempt number of a new page load.
 * `record` is the value that onLeave stored: { attempt, leftAt }. It can be damaged, so check each field.
 * If the page left to the app a short time ago and shows again, the app did not load. Continue the back-off.
 */
export function startAttempt(record: unknown, now: number): number {
	if (typeof record !== 'object' || record === null) return 0;
	const { attempt, leftAt } = record as { attempt?: unknown; leftAt?: unknown };
	if (typeof attempt !== 'number' || !Number.isInteger(attempt) || attempt < 0) return 0;
	if (typeof leftAt !== 'number' || !Number.isFinite(leftAt)) return 0;
	const age = now - leftAt;
	if (age < 0 || age >= BOUNCE_WINDOW_MS) return 0;
	return Math.min(attempt + 1, RETRY_DELAYS_MS.length);
}

export class OfflineController {
	private attempt = 0;
	private timer: number | null = null;
	private busy = false;
	private done = false;
	private readonly deps: OfflineDeps;

	constructor(deps: OfflineDeps, firstAttempt = 0) {
		this.deps = deps;
		this.attempt = firstAttempt;
	}

	start(): void {
		this.deps.status(this.deps.isOnline() ? 'The server does not answer. The app tries again.' : 'The phone has no network connection.');
		this.plan();
	}

	/** Check now. The "Try again" button, the "online" event and a return to the foreground call this. */
	async checkNow(): Promise<boolean> {
		if (this.done || this.busy) return false;
		this.busy = true;
		this.clear();
		this.deps.status('The app checks the connection…');
		let ok = false;
		try {
			ok = await this.deps.probe();
		} finally {
			this.busy = false;
		}
		if (ok) {
			this.done = true;
			this.deps.status('The server answered. The app opens again.');
			this.deps.onLeave?.(this.attempt);
			this.deps.leave(RETURN_URL);
			return true;
		}
		this.attempt++;
		this.deps.status(this.deps.isOnline() ? 'The server does not answer. The app tries again.' : 'The phone has no network connection.');
		this.plan();
		return false;
	}

	onOnline(): void {
		this.attempt = 0;
		void this.checkNow();
	}

	onVisible(): void {
		if (this.deps.isVisible()) void this.checkNow();
	}

	private plan(): void {
		if (this.done) return;
		this.clear();
		// No timer while the app is in the background. A return to the foreground checks at once.
		if (!this.deps.isVisible()) return;
		this.timer = this.deps.schedule(() => {
			this.timer = null;
			void this.checkNow();
		}, retryDelay(this.attempt));
	}

	private clear(): void {
		if (this.timer !== null) this.deps.cancel(this.timer);
		this.timer = null;
	}
}

/**
 * A probe with fetch. Only an answer of the app server with a 2xx status is true.
 * The request uses CORS. GET /healthz permits the local origins of the shells (scout/scout/api/app.py).
 * An error page of Cloudflare (502, 523, 530, a 403 challenge) has no CORS header, so fetch rejects.
 * The request has no header and no credentials, so the browser sends no preflight request.
 */
export async function fetchProbe(fetchFn: typeof fetch, url = PROBE_URL, timeoutMs = PROBE_TIMEOUT_MS): Promise<boolean> {
	const ctrl = new AbortController();
	const t = setTimeout(() => ctrl.abort(), timeoutMs);
	try {
		const res = await fetchFn(`${url}?t=${Date.now()}`, { mode: 'cors', credentials: 'omit', cache: 'no-store', signal: ctrl.signal });
		return res.ok === true;
	} catch {
		return false;
	} finally {
		clearTimeout(t);
	}
}
