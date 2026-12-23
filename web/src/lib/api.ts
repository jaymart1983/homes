// HTTP helper for the Scout API. Each request goes to the app origin only.
// A change request sends the CSRF token from the CSRF cookie (scout/scout/auth/sessions.py).
//
// Server restart (owner, 2026-11-18): during a deploy Cloudflare or the proxy answers for the app,
// with HTTP 502/503/504/52x/530 and an HTML or text page. isRestart() finds these answers.
// - A GET (and each other idempotent call) tries again with a backoff (1, 2, 4, 8, 8... s, about 60 s in all).
//   While it waits, the reconnect state is "retrying" (lib/components/ReconnectToast.svelte shows a toast).
// - A POST or a PATCH does not try again. It throws RestartError. The caller keeps the input of the person.
// - No panel shows the text of a proxy page. errorText() gives a short message.

const CSRF_COOKIE = '__Host-scout_csrf';
const CSRF_HEADER = 'X-CSRF-Token';
const SAFE = new Set(['GET', 'HEAD', 'OPTIONS']);
/** The methods that can run two times with the same result. Only these try again. */
const IDEMPOTENT = new Set(['GET', 'HEAD', 'OPTIONS', 'PUT']);
/** The answers of a proxy or of Cloudflare while the app restarts. */
const RESTART_STATUS = new Set([502, 503, 504, 520, 521, 522, 523, 524, 525, 526, 527, 530]);

/** The short text of a call that did not reach the app. */
export const RESTART_TEXT = "Couldn't reach Homes, try again.";
/** The text of the toast while calls try again. */
export const RECONNECT_TEXT = 'Homes is updating, reconnecting…';

export class ApiError extends Error {
	status: number;
	constructor(status: number, message: string) {
		super(message);
		this.status = status;
	}
}

/** The call did not reach the app: a proxy answer or a network failure (status 0). */
export class RestartError extends ApiError {
	constructor(status: number) {
		super(status, RESTART_TEXT);
	}
}

type Listener = () => void;
const unauthorizedListeners = new Set<Listener>();

/** Call fn when an API request gets 401. The session store uses this to show the login view. */
export function onUnauthorized(fn: Listener): () => void {
	unauthorizedListeners.add(fn);
	return () => unauthorizedListeners.delete(fn);
}

/** ok: no call waits. retrying: a call tries again. failed: a call stopped after the retry window. */
export type ReconnectState = 'ok' | 'retrying' | 'failed';
const reconnectListeners = new Set<(s: ReconnectState) => void>();
let reconnect: ReconnectState = 'ok';
let waiting = 0;

function setReconnect(s: ReconnectState): void {
	if (s === reconnect) return;
	reconnect = s;
	reconnectListeners.forEach((fn) => fn(s));
}

/** Call fn with each change of the reconnect state. */
export function onReconnect(fn: (s: ReconnectState) => void): () => void {
	reconnectListeners.add(fn);
	fn(reconnect);
	return () => reconnectListeners.delete(fn);
}

export function csrfToken(): string {
	if (typeof document === 'undefined') return '';
	for (const part of document.cookie.split(';')) {
		const [name, ...rest] = part.trim().split('=');
		if (name === CSRF_COOKIE) return decodeURIComponent(rest.join('='));
	}
	return '';
}

/**
 * True when the answer comes from a proxy or Cloudflare, not from the app.
 * json: the body is JSON (or empty). The app answers each error with JSON.
 */
export function isRestart(status: number, contentType: string | null, json: boolean): boolean {
	if (RESTART_STATUS.has(status)) return true;
	if (status >= 500 && !json) return true;
	// An HTML page on an API path is never an answer of the app.
	return (contentType ?? '').toLowerCase().includes('text/html');
}

/** The waits between the tries, in ms: 1, 2, 4, 8, 8... s, at most total ms in all. */
export function retryDelays(total = 60_000, first = 1000, cap = 8000): number[] {
	const out: number[] = [];
	let sum = 0;
	let d = first;
	while (sum + d <= total) {
		out.push(d);
		sum += d;
		d = Math.min(d * 2, cap);
	}
	if (sum < total) out.push(total - sum);
	return out;
}

/** True when a call with this method can try again. */
export function isIdempotent(method: string): boolean {
	return IDEMPOTENT.has(method.toUpperCase());
}

/** The network and the clock of the client. The unit tests replace them. */
export const transport = {
	fetch: (input: string, init: RequestInit): Promise<Response> => fetch(input, init),
	sleep: (ms: number, signal?: AbortSignal): Promise<void> =>
		new Promise((resolve, reject) => {
			if (signal?.aborted) return reject(signal.reason);
			const t = setTimeout(resolve, ms);
			signal?.addEventListener(
				'abort',
				() => {
					clearTimeout(t);
					reject(signal.reason);
				},
				{ once: true }
			);
		})
};

function detailText(body: unknown, status: number): string {
	if (body && typeof body === 'object' && 'detail' in body) {
		const detail = (body as { detail: unknown }).detail;
		if (typeof detail === 'string' && !/<[a-z!]/i.test(detail)) return detail;
		if (Array.isArray(detail)) return 'The request has a value that is not valid.';
	}
	return `The request failed with status ${status}.`;
}

export interface RequestOptions {
	method?: string;
	body?: unknown;
	signal?: AbortSignal;
	/** Do not tell the session store about a 401. The login steps use this. */
	quiet401?: boolean;
}

function isAbort(err: unknown, signal?: AbortSignal): boolean {
	return !!signal?.aborted || (err instanceof Error && err.name === 'AbortError');
}

export async function api<T>(path: string, opts: RequestOptions = {}): Promise<T> {
	if (!path.startsWith('/api/')) throw new Error('The API path must start with /api/.');
	const method = (opts.method ?? 'GET').toUpperCase();
	const headers: Record<string, string> = { Accept: 'application/json' };
	if (!SAFE.has(method)) headers[CSRF_HEADER] = csrfToken();
	let body: string | undefined;
	if (opts.body !== undefined) {
		headers['Content-Type'] = 'application/json';
		body = JSON.stringify(opts.body);
	}
	const delays = isIdempotent(method) ? retryDelays() : [];
	let counted = false;
	const release = () => {
		if (counted) waiting -= 1;
		counted = false;
	};
	const aborted = () => {
		release();
		if (waiting === 0 && reconnect === 'retrying') setReconnect('ok');
	};
	for (let attempt = 0; ; attempt++) {
		let status = 0;
		let type: string | null = null;
		let ok = false;
		let text = '';
		// A network failure (also in the body) leaves status 0.
		try {
			const res = await transport.fetch(path, { method, headers, body, credentials: 'same-origin', signal: opts.signal });
			const t = await res.text();
			status = res.status;
			type = res.headers.get('content-type');
			ok = res.ok;
			text = t;
		} catch (err) {
			if (isAbort(err, opts.signal)) {
				aborted();
				throw err;
			}
		}
		let parsed: unknown = null;
		let json = text === '';
		if (text) {
			try {
				parsed = JSON.parse(text);
				json = true;
			} catch {
				parsed = null;
			}
		}
		const down = status === 0 || isRestart(status, type, json);
		if (down) {
			if (attempt < delays.length) {
				if (!counted) {
					counted = true;
					waiting += 1;
				}
				setReconnect('retrying');
				try {
					await transport.sleep(delays[attempt], opts.signal);
				} catch (err) {
					aborted();
					throw err;
				}
				continue;
			}
			release();
			if (delays.length && waiting === 0) setReconnect('failed');
			throw new RestartError(status);
		}
		// Each answer of the app hides the toast.
		release();
		setReconnect('ok');
		if (!ok) {
			if (status === 401 && !opts.quiet401) unauthorizedListeners.forEach((fn) => fn());
			throw new ApiError(status, detailText(parsed, status));
		}
		return parsed as T;
	}
}

/** Throw RestartError for a proxy answer of a call that does not use api(). body: the JSON body or null. */
export function checkRestart(res: Response, body: unknown): void {
	if (isRestart(res.status, res.headers.get('content-type'), body !== null)) throw new RestartError(res.status);
}

/** A short text for an error. It never shows the text of a proxy page. */
export function errorText(err: unknown): string {
	if (err instanceof RestartError) return RESTART_TEXT;
	if (err instanceof ApiError) return /<[a-z!]/i.test(err.message) ? RESTART_TEXT : err.message;
	// fetch() throws a TypeError when the network fails.
	if (err instanceof TypeError && /fetch|network/i.test(err.message)) return RESTART_TEXT;
	if (err instanceof Error) return err.message;
	return 'An unknown error occurred.';
}
