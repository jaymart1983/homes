// Links on the place card and the event card (work package UI-02).
//
// - "Open in Google Maps" uses the public Maps URL form (https://www.google.com/maps/search/?api=1).
//   It needs no key and no Google account for the app. The app stores nothing from Google and shows no rating.
// - Each link is a normal link that a person taps: target _blank, rel "noopener noreferrer". No prefetch.
// - A website or event link must be http or https on a host name. A listing portal link stays plain text.

const GOOGLE_MAPS_SEARCH = 'https://www.google.com/maps/search/';
const PORTAL_DOMAINS = [
	'redfin.com',
	'zillow.com',
	'realtor.com',
	'homes.com',
	'trulia.com',
	'cdn-redfin.com',
	'rdcpix.com',
	'zillowstatic.com'
];

export interface MapsTarget {
	name?: unknown;
	address_line?: unknown;
	city?: unknown;
	state?: unknown;
	lat?: unknown;
	lon?: unknown;
	google_place_id?: unknown;
}

function text(v: unknown): string {
	return typeof v === 'string' ? v.trim() : '';
}

function finite(v: unknown): number | null {
	const n = typeof v === 'number' ? v : typeof v === 'string' && v.trim() ? Number(v) : NaN;
	return Number.isFinite(n) ? n : null;
}

/**
 * Return the "Open in Google Maps" link, or null when the place has no name and no point.
 * Query: name and address when the place has an address, name and city when it has a city,
 * else the point. A stored Google place id is added as query_place_id.
 */
export function googleMapsUrl(t: MapsTarget): string | null {
	const name = text(t.name);
	const address = text(t.address_line);
	const city = text(t.city);
	const state = text(t.state);
	const lat = finite(t.lat);
	const lon = finite(t.lon);
	let query = '';
	if (name && (address || city)) query = [name, address, city, state].filter(Boolean).join(', ');
	else if (lat !== null && lon !== null) query = `${lat.toFixed(6)},${lon.toFixed(6)}`;
	else if (name) query = name;
	if (!query) return null;
	const params = new URLSearchParams({ api: '1', query });
	const pid = text(t.google_place_id);
	if (pid && /^[A-Za-z0-9_-]{1,300}$/.test(pid)) params.set('query_place_id', pid);
	return `${GOOGLE_MAPS_SEARCH}?${params.toString()}`;
}

export function isPortalHost(host: string): boolean {
	const h = host.toLowerCase().replace(/\.$/, '');
	return PORTAL_DOMAINS.some((d) => h === d || h.endsWith(`.${d}`));
}

/** Return the URL when a person may open it with a tap, else null. A portal URL gives null (plain text). */
export function safeExternal(v: unknown): string | null {
	const raw = text(v);
	if (!raw || raw.length > 2048) return null;
	let u: URL;
	try {
		u = new URL(raw);
	} catch {
		return null;
	}
	if (u.protocol !== 'https:' && u.protocol !== 'http:') return null;
	if (u.username || u.password) return null;
	if (!u.hostname.includes('.') || /^[\d.]+$/.test(u.hostname) || u.hostname.startsWith('[')) return null;
	if (isPortalHost(u.hostname)) return null;
	return u.href;
}

/** Short text of a link for the card: the host name without "www.". */
export function linkHost(url: string): string {
	try {
		return new URL(url).hostname.replace(/^www\./, '');
	} catch {
		return url;
	}
}
