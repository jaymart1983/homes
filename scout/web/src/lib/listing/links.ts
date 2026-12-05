// Outside links of the listing panel (OWNER-DECISIONS.md, "Open in Zillow or Redfin", PLAN.md section 9.4
// and work package Z-02).
//
// Rules:
// - Each link is a normal link that the person taps. The page never loads, prefetches or previews it.
// - The link opens in a new tab with rel="noopener noreferrer" and no referrer.
// - No image from a portal. The app server never requests a portal page.
// - The panel has only these portal link forms. The API field portal_links supplies the URLs.
//   Redfin: REDFIN_ORIGIN + the stored Redfin path.
//   Zillow: ZILLOW_HOME + <zpid>_zpid/.
//   Zillow with no zpid (2026-11-20): ZILLOW_ADDRESS + <address slug>_rb/. The API builds the slug
//   (scout/scout/api/listings.py, zillow_address_url). The zpid link wins when the listing has a zpid.
//   A URL in a different form gives no button.
// - This module is the only file that can hold a portal URL. It can hold only the three texts below.
//   The eslint rule in scout/web/eslint.config.js enforces this (self-test: scout/ops/ci/web-link-rule.sh).
// - The Google Maps link is built from the address with no request.
// - Homes.com is dropped: no documented link form can be built from the address alone (PLAN.md section 12.4).

export interface PortalLink {
	scheme: string;
	label: string;
	url: string;
}

export interface OutsideLink {
	key: 'redfin' | 'zillow' | 'google_maps';
	label: string;
	url: string;
}

export interface SubtypeBadge {
	key: 'fsbo' | 'auction' | 'new_construction';
	label: string;
	title: string;
}

const REDFIN_ORIGIN = 'https://www.redfin.com';
const ZILLOW_HOME = 'https://www.zillow.com/homedetails/';
// The same path rule as the API (scout/scout/api/listings.py): one slash, then plain path characters.
// No query, no fragment, no space and no backslash.
const REDFIN_PATH = /^\/(?!\/)[A-Za-z0-9._~!$&'()*+,;=:@%/-]{1,400}$/;
// A portal path with an image file extension is an image address, not a listing page (E-8).
const IMAGE_PATH = /\.(jpe?g|png|gif|webp|avif|bmp|svg|ico|tiff?|heic)$/i;
const ZILLOW_TAIL = /^[0-9]{1,12}_zpid\/$/;
const ZILLOW_ADDRESS = 'https://www.zillow.com/homes/';
// The address slug: the street with a house number first, then 1 to 3 parts after ",-".
// Only ASCII letters, ASCII digits, "-" and ",". No dot, no slash, no "%", no query and no fragment.
// The same form as ZILLOW_SLUG_RE in scout/scout/api/listings.py.
const ZILLOW_ADDRESS_TAIL = /^[0-9][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*(?:,-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*){1,3}_rb\/$/;
const ZILLOW_SLUG_MAX = 200;
const ZILLOW_ORIGIN = new URL(ZILLOW_HOME).origin;

/** Return true when the browser reads the text as exactly this URL: the same host, no dot segments. */
function isCanonical(url: string, origin: string): boolean {
	try {
		const u = new URL(url);
		return u.href === url && u.origin === origin && u.username === '' && u.password === '';
	} catch {
		return false;
	}
}

/** Return the URL when it has the Redfin link form. Each other value gives null. */
export function redfinUrl(url: unknown): string | null {
	if (typeof url !== 'string' || !url.startsWith(`${REDFIN_ORIGIN}/`)) return null;
	const path = url.slice(REDFIN_ORIGIN.length);
	if (path === '/' || !REDFIN_PATH.test(path) || IMAGE_PATH.test(path)) return null;
	return isCanonical(url, REDFIN_ORIGIN) ? url : null;
}

/**
 * Return the URL when it has one of the two Zillow link forms: the zpid form or the address form.
 * Each other value gives null.
 */
export function zillowUrl(url: unknown): string | null {
	if (typeof url !== 'string') return null;
	if (url.startsWith(ZILLOW_HOME)) {
		if (!ZILLOW_TAIL.test(url.slice(ZILLOW_HOME.length))) return null;
	} else if (url.startsWith(ZILLOW_ADDRESS)) {
		const tail = url.slice(ZILLOW_ADDRESS.length);
		if (tail.length > ZILLOW_SLUG_MAX + '_rb/'.length || !ZILLOW_ADDRESS_TAIL.test(tail)) return null;
	} else {
		return null;
	}
	return isCanonical(url, ZILLOW_ORIGIN) ? url : null;
}

function addressText(l: Record<string, unknown>): string {
	const s = (v: unknown) => (typeof v === 'string' ? v.trim() : '');
	const street = [s(l.address_line), s(l.unit) ? `Unit ${s(l.unit)}` : ''].filter(Boolean).join(' ');
	const cityLine = [s(l.city), [s(l.state), s(l.postal_code)].filter(Boolean).join(' ')].filter(Boolean).join(', ');
	return [street, cityLine].filter(Boolean).join(', ');
}

/** Return the first URL of the scheme that passes the form check. */
function portalUrl(portal: unknown[], scheme: string, check: (url: unknown) => string | null): string | null {
	for (const p of portal) {
		if (typeof p !== 'object' || p === null || (p as PortalLink).scheme !== scheme) continue;
		const url = check((p as PortalLink).url);
		if (url) return url;
	}
	return null;
}

/** Return the outside links of a listing: Redfin and Zillow (when stored) and Google Maps. */
export function outsideLinks(l: Record<string, unknown>): OutsideLink[] {
	const out: OutsideLink[] = [];
	const portal: unknown[] = Array.isArray(l.portal_links) ? l.portal_links : [];
	// The label is a fixed text. It never comes from the data.
	const redfin = portalUrl(portal, 'redfin', redfinUrl);
	if (redfin) out.push({ key: 'redfin', label: 'Open in Redfin', url: redfin });
	const zillow = portalUrl(portal, 'zillow', zillowUrl);
	if (zillow) out.push({ key: 'zillow', label: 'Open in Zillow', url: zillow });
	const address = addressText(l);
	if (address && typeof l.address_line === 'string' && l.address_line.trim()) {
		out.push({
			key: 'google_maps',
			label: 'Open in Google Maps',
			url: `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(address)}`
		});
	} else if (typeof l.lat === 'number' && typeof l.lon === 'number') {
		out.push({
			key: 'google_maps',
			label: 'Open in Google Maps',
			url: `https://www.google.com/maps/search/?api=1&query=${l.lat.toFixed(6)},${l.lon.toFixed(6)}`
		});
	}
	return out;
}

const SUBTYPE_BADGES: ReadonlyMap<unknown, SubtypeBadge> = new Map<unknown, SubtypeBadge>([
	['fsbo', { key: 'fsbo', label: 'FSBO', title: 'For sale by owner (Zillow)' }],
	['auction', { key: 'auction', label: 'Auction', title: 'Auction (Zillow)' }],
	['new_construction', { key: 'new_construction', label: 'New construction', title: 'New construction (Zillow)' }]
]);

/**
 * Return the badge of a listing from its Zillow subtype (API field zillow_subtype).
 * Only fsbo, auction and new_construction have a badge. Each other value gives null.
 */
export function subtypeBadge(l: Record<string, unknown>): SubtypeBadge | null {
	return SUBTYPE_BADGES.get(l.zillow_subtype) ?? null;
}

const DEFAULT_IMG_PROXY_ORIGIN = 'https://img.scoutguide.net';
const PORTAL_HOST = /(^|\.)(redfin|zillow|realtor|homes|trulia|cdn-redfin|rdcpix|zillowstatic)\.com$/i;

/** Parse and validate a configured photo proxy origin. Falls back to the default origin. */
export function parseProxyOrigin(raw: string | null | undefined): string {
	const value = (raw ?? '').trim().replace(/\/+$/, '');
	if (!value) return DEFAULT_IMG_PROXY_ORIGIN;
	try {
		const u = new URL(value);
		if (u.protocol !== 'https:' || !u.hostname || u.port || u.username || u.password) return DEFAULT_IMG_PROXY_ORIGIN;
		if (u.pathname !== '/' || u.search || u.hash) return DEFAULT_IMG_PROXY_ORIGIN;
		if (PORTAL_HOST.test(u.hostname)) return DEFAULT_IMG_PROXY_ORIGIN;
		return u.origin;
	} catch {
		return DEFAULT_IMG_PROXY_ORIGIN;
	}
}

function configuredProxyOrigin(): string {
	if (typeof document === 'undefined') return DEFAULT_IMG_PROXY_ORIGIN;
	const raw = document.querySelector('meta[name="scout-img-proxy"]')?.getAttribute('content');
	return parseProxyOrigin(raw);
}

/** The app shows a photo only from the signed proxy host (E-7). Each other URL gives null. */
export function proxyImage(url: unknown, origin?: string): string | null {
	const base = origin ? parseProxyOrigin(origin) : configuredProxyOrigin();
	return typeof url === 'string' && url.startsWith(`${base}/r/`) ? url : null;
}
