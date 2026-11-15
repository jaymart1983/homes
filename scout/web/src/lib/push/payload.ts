// Push payload rules of the service worker (MOB-01). The worker (scout/scout/jobs/push.py) writes the payload:
// { title, body, url, tag }. The url is an app path. The service worker opens only an app path.
// A mail push (M8a) also has badge: the count of unread Inbox threads for the app icon.

export interface PushNote {
	title: string;
	body: string;
	url: string;
	tag: string;
	badge?: number;
}

const FALLBACK: PushNote = { title: 'Scout Guide', body: 'Open Scout to see the news.', url: '/', tag: 'scout' };

/** Return the path when it is an app path. Return "/" for each other value (a full URL, "//host", text). */
export function appPath(value: unknown): string {
	if (typeof value !== 'string' || !value.startsWith('/') || value.startsWith('//') || value.includes('\\')) return '/';
	return value.length > 500 ? '/' : value;
}

function text(value: unknown, fallback: string, max: number): string {
	if (typeof value !== 'string') return fallback;
	const clean = value.replace(/\s+/g, ' ').trim();
	return clean ? clean.slice(0, max) : fallback;
}

/** Return the badge count when it is a whole number from 0 to 9999. */
export function badgeCount(value: unknown): number | undefined {
	return typeof value === 'number' && Number.isInteger(value) && value >= 0 && value <= 9999 ? value : undefined;
}

/** Read the push data as a note. A payload that is not valid JSON gives the fallback note. */
export function readPush(data: string | null | undefined): PushNote {
	if (!data) return FALLBACK;
	let parsed: unknown;
	try {
		parsed = JSON.parse(data);
	} catch {
		return FALLBACK;
	}
	if (!parsed || typeof parsed !== 'object') return FALLBACK;
	const p = parsed as Record<string, unknown>;
	return {
		title: text(p.title, FALLBACK.title, 120),
		body: text(p.body, '', 300),
		url: appPath(p.url),
		tag: text(p.tag, FALLBACK.tag, 64),
		badge: badgeCount(p.badge)
	};
}
