// Frozen copy of lib/chat/links.ts (AIR-PLAN 3.2).
// Link rules of the chat (subsystem-shared-chat.md 9.1).
// Only an internal chip and a URL on the link allowlist become a link. Each other URL shows as plain text.
// This module has no import, so the browser tests can load it as plain TypeScript.

export type EntityKind = 'area' | 'listing' | 'place' | 'event';

export interface LinkTarget {
	href: string;
	/** True: a page of this app. The link opens in the same tab. */
	internal: boolean;
}

// The link allowlist. An entry is a host name, with an optional path prefix.
// Google Maps is here because the place card has "Open in Google Maps" already (work package UI-02).
// A listing portal is never on this list (CLAUDE.md section 8).
export const LINK_ALLOWLIST: { host: string; path?: string }[] = [
	{ host: 'app.scoutguide.net' },
	{ host: 'www.google.com', path: '/maps' },
	// Only the /maps path. Another path, for example the redirector /url?q=, can go to any site.
	{ host: 'maps.google.com', path: '/maps' },
	{ host: 'maps.app.goo.gl' }
];

const MAX_URL = 2000;

/**
 * Return the link of a URL text, or null when the URL must show as plain text.
 * origin is the origin of the app page (location.origin).
 */
export function linkTarget(raw: string, origin: string): LinkTarget | null {
	if (raw.length > MAX_URL) return null;
	let url: URL;
	try {
		url = new URL(raw);
	} catch {
		return null;
	}
	if (url.username || url.password) return null;
	if (url.origin === origin && (url.protocol === 'https:' || url.protocol === 'http:')) {
		// An API path or a file path is not a page of the app.
		if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/mcp')) return null;
		// A path that starts with "//" is a link to another host. The parser makes "/\" into "//" too.
		if (url.pathname.startsWith('//')) return null;
		const href = url.pathname + url.search + url.hash;
		// Check the relative link again. It must open a page of the same origin.
		let back: URL;
		try {
			back = new URL(href, origin);
		} catch {
			return null;
		}
		if (back.origin !== origin) return null;
		return { href, internal: true };
	}
	if (url.protocol !== 'https:' || (url.port && url.port !== '443')) return null;
	for (const entry of LINK_ALLOWLIST) {
		if (url.hostname !== entry.host) continue;
		if (entry.path && url.pathname !== entry.path && !url.pathname.startsWith(entry.path + '/')) continue;
		return { href: url.href, internal: false };
	}
	return null;
}

/**
 * Return the app page that shows a record on the map, or null when the app cannot build it.
 * An area link needs the slug of the area. The chips route of the thread gives it.
 */
export function chipHref(type: EntityKind, id: number, slug: string | null = null): string | null {
	if (!Number.isSafeInteger(id) || id < 1) return null;
	if (type === 'listing') return `/?listing=${id}`;
	if (type === 'place') return `/p/${id}`;
	if (type === 'event') return `/e/${id}`;
	if (type === 'area') return slug && /^[a-z0-9][a-z0-9-]{0,79}$/.test(slug) ? `/?sel=area:${slug}` : null;
	return null;
}
