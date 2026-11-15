// Deep links of PLAN.md section 7.5 (work package DL-01). scout/scout/core/links.py builds the same URL forms
// on the server for MCP results, push payloads, mail templates and chat chips.
//
// Each form opens a view of the app:
//   /l/<id>          the map with the listing panel (/?listing=<id>). ?tab=research opens the Research tab (AG-9).
//   /p/<id>          the map with the place selected, or the place page when the map layer does not show it
//   /e/<id>          the event page (phase 2 has no event layer)
//   /a/<slug>        the map fitted to the area (/?sel=area:<slug>)
//   /n/<id>          the Plan page with the note open (/plan?note=<id>)
//   /s/<id>          the submission page
//   /map?c=&layers=&sel=   the map with that view
// The link pages replace the history entry, so the Back button does not open the link page again.

export type SelKind = 'listing' | 'place' | 'event' | 'area' | 'note' | 'news_item';
export type LayerKey = 'listings' | 'campgrounds' | 'planNotes';

export interface MapSel {
	kind: SelKind;
	/** The record id, or the slug for an area. */
	key: string;
}

const ID_RE = /^[1-9][0-9]{0,15}$/;
const SLUG_RE = /^[a-z0-9][a-z0-9-]{0,79}$/;
const SEL_RE = /^(listing|place|event|area|note|news_item):([a-z0-9][a-z0-9-]{0,79})$/;

// Layer names of a map link and the layer of the web app for each name. links.py MAP_LAYERS has the names.
const LAYER_NAMES: Record<string, LayerKey> = {
	listings: 'listings',
	campgrounds: 'campgrounds',
	places: 'campgrounds',
	notes: 'planNotes',
	plan_notes: 'planNotes'
};

/** Return the record id of a path part, or null when it is not a positive integer. */
export function parseId(value: string | null | undefined): number | null {
	return value && ID_RE.test(value) ? Number(value) : null;
}

/** Return the area slug of a path part, or null when it is not a valid slug. */
export function parseSlug(value: string | null | undefined): string | null {
	return value && SLUG_RE.test(value) ? value : null;
}

/** Read sel=<type>:<id>. An area takes a slug. Each other type takes an id. A bad value gives null. */
export function parseSel(value: string | null | undefined): MapSel | null {
	const m = SEL_RE.exec(value ?? '');
	if (!m) return null;
	const kind = m[1] as SelKind;
	if (kind !== 'area' && !ID_RE.test(m[2])) return null;
	return { kind, key: m[2] };
}

/** Read layers=<list>. Unknown names are ignored. Each layer key comes one time. */
export function parseLayers(value: string | null | undefined): LayerKey[] {
	const out: LayerKey[] = [];
	for (const name of (value ?? '').split(',')) {
		const key = LAYER_NAMES[name.trim()];
		if (key && !out.includes(key)) out.push(key);
	}
	return out;
}

/** Read c=<lat>,<lon>,<zoom>. Return the text when the values are in range, else null. */
export function parseCenter(value: string | null | undefined): string | null {
	const parts = (value ?? '').split(',');
	if (parts.length !== 3 || parts.some((p) => p.trim() === '')) return null;
	const [lat, lon, zoom] = parts.map(Number);
	if (![lat, lon, zoom].every(Number.isFinite)) return null;
	if (lat < -90 || lat > 90 || lon < -180 || lon > 180 || zoom < 0 || zoom > 22) return null;
	return `${lat},${lon},${zoom}`;
}

export function listingTarget(id: number, view: string | null = null, tab: string | null = null): string {
	return `/?listing=${id}` + (view === 'photos' ? '&view=photos' : '') + (tab === 'research' ? '&tab=research' : '');
}

export function noteTarget(id: number): string {
	return `/plan?note=${id}`;
}

export function areaTarget(slug: string): string {
	return `/?sel=area:${slug}`;
}

export function eventTarget(id: number): string {
	return `/e/${id}`;
}

/** The map view of one place with its point. The map selects the place when its layer shows it. */
export function placeMapTarget(id: number, lat: number, lon: number): string {
	return `/?c=${lat.toFixed(5)},${lon.toFixed(5)},15&layers=campgrounds&sel=place:${id}`;
}

/** The map view of a point with no record, for example an event or a place that the map does not show. */
export function pointMapTarget(lat: number, lon: number, zoom = 15): string {
	return `/?c=${lat.toFixed(5)},${lon.toFixed(5)},${zoom}`;
}

/**
 * Return the in-app target of a map link /map?c=&layers=&sel=.
 * Only the valid parts stay. A listing selection also sets listing=<id>, which opens the listing panel.
 * An event selection opens the event page, because phase 2 has no event layer.
 */
export function mapTarget(params: { get(name: string): string | null }): string {
	const sel = parseSel(params.get('sel'));
	const center = parseCenter(params.get('c'));
	if (sel?.kind === 'event' && !center) return eventTarget(Number(sel.key));
	const out = new URLSearchParams();
	if (center) out.set('c', center);
	const layers = (params.get('layers') ?? '')
		.split(',')
		.map((s) => s.trim())
		.filter((s) => s in LAYER_NAMES);
	if (layers.length) out.set('layers', [...new Set(layers)].join(','));
	if (sel && sel.kind !== 'news_item' && sel.kind !== 'event') out.set('sel', `${sel.kind}:${sel.key}`);
	if (sel?.kind === 'listing') out.set('listing', sel.key);
	const q = out.toString().replaceAll('%2C', ',').replaceAll('%3A', ':');
	return q ? `/?${q}` : '/';
}
