// HTTP helper for the Scout API. Each request goes to the app origin only.
// A change request sends the CSRF token from the CSRF cookie (scout/scout/auth/sessions.py).

const CSRF_COOKIE = '__Host-scout_csrf';
const CSRF_HEADER = 'X-CSRF-Token';
const SAFE = new Set(['GET', 'HEAD', 'OPTIONS']);

export class ApiError extends Error {
	status: number;
	constructor(status: number, message: string) {
		super(message);
		this.status = status;
	}
}

type Listener = () => void;
const unauthorizedListeners = new Set<Listener>();

/** Call fn when an API request gets 401. The session store uses this to show the login view. */
export function onUnauthorized(fn: Listener): () => void {
	unauthorizedListeners.add(fn);
	return () => unauthorizedListeners.delete(fn);
}

export function csrfToken(): string {
	for (const part of document.cookie.split(';')) {
		const [name, ...rest] = part.trim().split('=');
		if (name === CSRF_COOKIE) return decodeURIComponent(rest.join('='));
	}
	return '';
}

function detailText(body: unknown, status: number): string {
	if (body && typeof body === 'object' && 'detail' in body) {
		const detail = (body as { detail: unknown }).detail;
		if (typeof detail === 'string') return detail;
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
	const res = await fetch(path, { method, headers, body, credentials: 'same-origin', signal: opts.signal });
	const text = await res.text();
	let parsed: unknown = null;
	if (text) {
		try {
			parsed = JSON.parse(text);
		} catch {
			parsed = null;
		}
	}
	if (!res.ok) {
		if (res.status === 401 && !opts.quiet401) unauthorizedListeners.forEach((fn) => fn());
		throw new ApiError(res.status, detailText(parsed, res.status));
	}
	return parsed as T;
}

export function errorText(err: unknown): string {
	if (err instanceof ApiError) return err.message;
	if (err instanceof Error) return err.message;
	return 'An unknown error occurred.';
}
