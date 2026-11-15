// Link rules for the phone shell (PLAN.md section 7.5, MOB-02).
// The native link policy (ios/App/App/ScoutLinkPolicy.swift) uses the same rules. Keep both in agreement.

export const APP_HOST = 'app.scoutguide.net';
export const APP_ORIGIN = `https://${APP_HOST}`;

/** The longest app path that the shell accepts. */
export const MAX_PATH_LENGTH = 2048;

/**
 * Path forms that a universal link opens in the app (PLAN.md section 7.5).
 * The server lists the same forms in LINK_PATTERNS (scout/scout/api/wellknown.py, DL-01).
 * The server makes the universal link document. The shell holds no copy.
 */
export const DEEP_LINK_FORMS: readonly { form: string; pattern: RegExp }[] = [
	{ form: '/l/<listing id>', pattern: /^\/l\/[A-Za-z0-9_-]{1,64}$/ },
	{ form: '/p/<place id>', pattern: /^\/p\/[A-Za-z0-9_-]{1,64}$/ },
	{ form: '/e/<event id>', pattern: /^\/e\/[A-Za-z0-9_-]{1,64}$/ },
	{ form: '/a/<area slug>', pattern: /^\/a\/[a-z0-9-]{1,64}$/ },
	{ form: '/n/<note id>', pattern: /^\/n\/[A-Za-z0-9_-]{1,64}$/ },
	{ form: '/s/<submission id>', pattern: /^\/s\/[A-Za-z0-9_-]{1,64}$/ },
	{ form: '/map', pattern: /^\/map$/ }
];

/** Server paths that are not views of the app. The shell never opens them as a view. */
const NOT_A_VIEW = /^\/(api|mcp|oauth|auth|\.well-known|healthz|img|tiles)(\/|$)/;

// Control characters (U+0000 to U+001F and U+007F) and the backslash are not valid in an app path.
// eslint-disable-next-line no-control-regex
const BAD_CHARS = /[\u0000-\u001f\u007f\\]/;

/**
 * Return the app path (path, query and fragment) if the input is a safe path in the app. Return null if not.
 * Push messages and notifications carry such a path (ops.notification.link).
 */
export function safeAppPath(input: unknown): string | null {
	if (typeof input !== 'string') return null;
	if (input.length === 0 || input.length > MAX_PATH_LENGTH) return null;
	if (!input.startsWith('/') || input.startsWith('//')) return null;
	if (BAD_CHARS.test(input)) return null;
	let url: URL;
	try {
		url = new URL(input, APP_ORIGIN);
	} catch {
		return null;
	}
	if (url.origin !== APP_ORIGIN) return null;
	if (NOT_A_VIEW.test(url.pathname)) return null;
	return url.pathname + url.search + url.hash;
}

/**
 * Return the app path of a full URL on the app origin. Return null for each other URL.
 * Universal links (appUrlOpen) and links from the mail frame use this function.
 */
export function appPathFromUrl(input: unknown): string | null {
	if (typeof input !== 'string' || input.length > MAX_PATH_LENGTH + APP_ORIGIN.length) return null;
	let url: URL;
	try {
		url = new URL(input);
	} catch {
		return null;
	}
	if (url.protocol !== 'https:' || url.hostname !== APP_HOST || url.port !== '') return null;
	if (url.username !== '' || url.password !== '') return null;
	return safeAppPath(url.pathname + url.search + url.hash);
}

/** True if the path (with or without a query) is one of the deep link forms of section 7.5. */
export function isDeepLinkPath(path: string): boolean {
	const pathname = path.split(/[?#]/, 1)[0] ?? '';
	return DEEP_LINK_FORMS.some((f) => f.pattern.test(pathname));
}

export type LinkDecision =
	| { kind: 'default' }
	| { kind: 'external' }
	| { kind: 'in-app'; path: string };

const EXTERNAL_SCHEMES = new Set(['http:', 'https:', 'mailto:', 'tel:', 'sms:', 'maps:', 'facetime:']);

/**
 * Decide what the shell does when the person taps a link.
 * - A link to another host, or a mail, phone or map link, opens in the system app (Safari, Mail, Phone, Maps).
 * - A link to the app origin in the main frame stays in the web view (default).
 * - A link to the app origin in a sub-frame (for example the mail frame) opens the view in the main frame.
 * - Other schemes (about:, blob:, data:, the local capacitor: page) get the default behavior.
 */
export function decideLink(input: string, isMainFrame: boolean): LinkDecision {
	let url: URL;
	try {
		url = new URL(input);
	} catch {
		return { kind: 'default' };
	}
	if (!EXTERNAL_SCHEMES.has(url.protocol)) return { kind: 'default' };
	if (url.protocol === 'https:' && url.hostname === APP_HOST && url.port === '') {
		if (isMainFrame) return { kind: 'default' };
		const path = appPathFromUrl(input);
		return path ? { kind: 'in-app', path } : { kind: 'external' };
	}
	return { kind: 'external' };
}
