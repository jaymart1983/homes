// Outside links of the listing panel (OWNER-DECISIONS.md, "Open in Zillow or Redfin", and PLAN.md section 9.4).
//
// Rules:
// - Each link is a normal link that the person taps. The page never loads, prefetches or previews it.
// - The link opens in a new tab with rel="noopener noreferrer" and no referrer.
// - No image from a portal. The app server never requests a portal page.
// - The Redfin link comes from the stored portal path (API field portal_links). The Zillow and Google Maps
//   links are built from the address with no request.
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

const REDFIN = /^https:\/\/www\.redfin\.com\/[A-Za-z0-9._~!$&'()*+,;=:@%/-]{1,400}$/;

function addressText(l: Record<string, unknown>): string {
	const s = (v: unknown) => (typeof v === 'string' ? v.trim() : '');
	const street = [s(l.address_line), s(l.unit) ? `Unit ${s(l.unit)}` : ''].filter(Boolean).join(' ');
	const cityLine = [s(l.city), [s(l.state), s(l.postal_code)].filter(Boolean).join(' ')].filter(Boolean).join(', ');
	return [street, cityLine].filter(Boolean).join(', ');
}

/** Return the outside links of a listing: Redfin (when stored), Zillow and Google Maps. */
export function outsideLinks(l: Record<string, unknown>): OutsideLink[] {
	const out: OutsideLink[] = [];
	const portal = Array.isArray(l.portal_links) ? (l.portal_links as PortalLink[]) : [];
	const redfin = portal.find((p) => p && p.scheme === 'redfin' && typeof p.url === 'string' && REDFIN.test(p.url));
	if (redfin) out.push({ key: 'redfin', label: 'Open in Redfin', url: redfin.url });
	const address = addressText(l);
	if (address && typeof l.address_line === 'string' && l.address_line.trim()) {
		// Zillow address search form. It needs no Zillow id.
		const slug = address.replace(/[^A-Za-z0-9]+/g, '-').replace(/^-+|-+$/g, '');
		out.push({ key: 'zillow', label: 'Open in Zillow', url: `https://www.zillow.com/homes/${encodeURIComponent(slug)}_rb/` });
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

/** The app shows a photo only from the signed proxy host (E-7). Each other URL gives null. */
export function proxyImage(url: unknown): string | null {
	return typeof url === 'string' && url.startsWith('https://img.scoutguide.net/r/') ? url : null;
}
