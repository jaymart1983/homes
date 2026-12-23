// The hover card data of each map layer (owner, 2026-11-18): "Any layer item should have the hover to show details".
// - Each layer gives one peek(feature) function. A new layer adds one entry to PEEKS.
// - A peek uses only the feature properties. It sends no request. MapView adds the listing photo,
//   the listing mortgage line and a cached place photo after the card shows.
// - pick.ts takes the feature on top. The card and the click use the same pick.
import { price } from '../format';
import { factsText } from '../listing/cards';
import { eventTime } from '../place/dates';
import { isUnverified, UNVERIFIED_NOTE } from '../place/location';
import { STATUS_LABEL, isStatus } from '../place/status';

/** The data of one hover card. */
export interface Peek {
	/** One key for each feature, for example "listing:7". The card stays while the key stays. */
	key: string;
	kind: 'listing' | 'stack' | 'place' | 'places' | 'event' | 'cluster' | 'area' | 'report' | 'optional';
	title: string;
	lines: string[];
	/** The listing of a listing card. MapView adds its photo and mortgage line. */
	listingId?: number;
	/** The place of a place card. MapView adds a photo that the server already has. */
	placeId?: number;
}

/** The fields of a map feature that a peek reads. */
export interface PeekFeature {
	id?: number | string;
	layer: { id: string };
	properties: Record<string, unknown>;
}

/** Page data that the feature properties do not have. */
export interface PeekContext {
	/** The label of a place category key. */
	category: (key: unknown) => string;
	/** The name of the active cluster rule. */
	rule: string;
	/** The title and the text lines of an optional layer point (crime, air, weather). */
	optional?: (layerId: string, props: Record<string, unknown>) => { title: string; lines: string[] } | null;
}

export type PeekFn = (f: PeekFeature, ctx: PeekContext) => Peek | null;

function text(v: unknown): string {
	return typeof v === 'string' ? v.trim() : typeof v === 'number' && Number.isFinite(v) ? String(v) : '';
}

function num(v: unknown): number | null {
	const n = typeof v === 'string' && v.trim() ? Number(v) : v;
	return typeof n === 'number' && Number.isFinite(n) ? n : null;
}

function fid(f: PeekFeature): number {
	return Number(f.id ?? f.properties.id);
}

function plural(n: number, one: string, many = `${one}s`): string {
	return `${n.toLocaleString('en-US')} ${n === 1 ? one : many}`;
}

function place(f: PeekFeature, ctx: PeekContext): Peek | null {
	const p = f.properties;
	const id = fid(f);
	if (!Number.isInteger(id) || id <= 0) return null;
	const status = isStatus(p.status) && p.status !== 'unknown' ? STATUS_LABEL[p.status] : '';
	return {
		key: `place:${id}`,
		kind: 'place',
		title: text(p.name) || ctx.category(p.category),
		lines: [
			[ctx.category(p.category), status].filter(Boolean).join(' · '),
			[text(p.address_line), text(p.city)].filter(Boolean).join(', '),
			isUnverified(p) ? UNVERIFIED_NOTE : ''
		],
		placeId: id
	};
}

function listing(f: PeekFeature): Peek | null {
	const p = f.properties;
	const id = fid(f);
	if (!Number.isInteger(id) || id <= 0) return null;
	const n = num(p.stack_n) ?? 1;
	const address = [text(p.address_line), text(p.city)].filter(Boolean).join(', ');
	// A stack of units opens a list on a click. Its card shows the count.
	if (n > 1) return { key: `stack:${text(p.stack_key)}`, kind: 'stack', title: plural(n, 'listing'), lines: [address] };
	return {
		key: `listing:${id}`,
		kind: 'listing',
		title: price(p.list_price),
		lines: [[text(p.address_line), p.unit ? `Unit ${text(p.unit)}` : '', text(p.city)].filter(Boolean).join(', '), factsText({ beds: num(p.beds), baths: num(p.baths), sqft: num(p.sqft) })],
		listingId: id
	};
}

const REPORT_KIND: Record<string, string> = { parcel: 'Parcel', permit: 'Permit', activity: 'Activity', plan: 'Plan' };

/** The peek function of each layer. The layer ids are the MapLibre layer ids. */
export const PEEKS: Record<string, PeekFn> = {
	'listings-selected': listing,
	'listings-pinned': listing,
	'listings-price': listing,
	'listings-stacks': listing,
	'listings-dots': listing,
	'campgrounds-points': place,
	'places-points': place,
	'places-clusters': (f) => {
		const n = num(f.properties.point_count) ?? 0;
		return { key: `places:${text(f.properties.cluster_id)}`, kind: 'places', title: plural(n, 'place'), lines: ['Click to zoom in'] };
	},
	'events-points': (f) => {
		const p = f.properties;
		const id = fid(f);
		const count = num(p.count) ?? 1;
		const when = eventTime(p.starts_at, { allDay: p.all_day === true, tz: text(p.tz) || undefined });
		return {
			key: `event:${id}`,
			kind: 'event',
			title: text(p.title) || 'Event',
			lines: [count > 1 ? `${when} · ${plural(count, 'date')}` : when, text(p.venue), p.status === 'cancelled' ? 'Cancelled' : p.status === 'postponed' ? 'Postponed' : '']
		};
	},
	'amenity-clusters-fill': (f, ctx) => {
		const p = f.properties;
		const n = num(p.n_places) ?? 0;
		const homes = num(p.homes);
		return {
			key: `cluster:${text(p.id) || text(f.id)}`,
			kind: 'cluster',
			title: [ctx.rule, text(p.area)].filter(Boolean).join(' · ') || 'Cluster',
			lines: [plural(n, 'place'), homes === null ? '' : plural(Math.round(homes), 'home')]
		};
	},
	'saved-area-line': (f) => {
		const p = f.properties;
		const n = num(p.listing_count);
		return { key: `area:${fid(f)}`, kind: 'area', title: text(p.name) || 'Saved area', lines: [n === null ? '' : plural(n, 'listing')] };
	},
	'area-report-parcel-fill': report,
	'area-report-item-point': report,
	'area-report-item-line': report,
	'area-report-item-fill': report
};

function report(f: PeekFeature): Peek {
	const p = f.properties;
	const type = text(p.item_type);
	const band = num(p.band_mi);
	const kind = text(p.kind);
	return {
		key: `report:${type}:${text(p.item_id)}`,
		kind: 'report',
		title: type === 'parcel' ? `Parcel ${text(p.title)}`.trim() : text(p.title) || REPORT_KIND[type] || 'Report item',
		lines: [
			[REPORT_KIND[type] ?? '', kind].filter(Boolean).join(' · '),
			text(p.relation) === 'on_parcel' ? 'On the parcel' : band === null ? '' : `Within ${band} mi`
		]
	};
}

/** The card of a feature, or null when its layer has no card. An optional layer uses ctx.optional. */
export function peekOf(f: PeekFeature, ctx: PeekContext): Peek | null {
	const fn = PEEKS[f.layer.id];
	if (fn) return fn(f, ctx);
	const o = ctx.optional?.(f.layer.id, f.properties);
	if (!o) return null;
	return { key: `optional:${f.layer.id}:${text(f.id) || o.title}`, kind: 'optional', title: o.title, lines: o.lines };
}
