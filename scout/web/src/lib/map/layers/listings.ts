// Listing layer of the map (AIR-PLAN section 4, "S5 Map", markers). Zillow-style markers (owner, 2026-11-17).
//
// - No clusters. Below PRICE_ZOOM each listing is a small dark red dot with a white edge.
//   The dot gets smaller when the map zooms out. A viewed listing has a pink dot.
//   A new listing and an up-rated listing get a tiny icon in the dot (sparkle, heart).
// - From PRICE_ZOOM each listing shows a price pill ("750K", "1.05M"), with a pointer to its point.
//   All pills show. Pills can overlap. New listings and up-rated listings draw on top.
//   A new listing shows "New" above the price. A rated listing shows its rating emojis before the price
//   (2026-11-18): the persons first, at most 2. With no person rating, the AiR or AiF emoji with a small sparkle.
// - The app draws each pill image on a canvas when the map asks for it (styleimagemissing).
//   The image id holds the style and the text, so equal pills share one image.
// - Stacks: listings at the same point (condo buildings, legacy rows with one shared point) draw one dot.
//   From PRICE_ZOOM the stack shows a count badge. A tap opens the list of the stack.
// - No layer draws a photo.
// The filter sheet (lib/listing/filters.ts) removes rows before this module sees them.
import type { GeoJSONSource, Map as MapLibreMap } from 'maplibre-gl';
import type { PillRating } from '../../listing/ratings';

export const LISTINGS = 'listings';

/** Price pills and stack badges show from this zoom. */
export const PRICE_ZOOM = 11.5;
/** The tiny icons in the dots show from this zoom. */
export const DOT_ICON_ZOOM = 9.5;
/** Dot radius in pixels at each zoom stop: [zoom, radius]. */
export const DOT_RADIUS_STOPS: [number, number][] = [
	[6, 2],
	[9, 4],
	[11, 6.5],
	[13, 8]
];
/** A listing is new for this many days after its list date. */
export const NEW_DAYS = 7;
/** Two listings closer than this (in degrees, about 1 m) share one stack. */
const STACK_DECIMALS = 5;

export const LISTING_LAYERS = [
	'listings-dots',
	'listings-dot-icons',
	'listings-stacks',
	'listings-stack-count',
	'listings-selected-pulse',
	'listings-price',
	'listings-selected'
];
/** Round 4: the selected listing. A large dark pill on top of each other marker, at each zoom. */
export const SELECTED_LAYERS = ['listings-selected-pulse', 'listings-selected'];
/** Prefix of the image id of the selected pill: "lps|<label>". */
export const SELECTED_PREFIX = 'lps|';
/** Prefix of the image id of a pinned pill that the filters hide: "lpx|<label>". The selected look with a dashed edge. */
export const PINNED_PREFIX = 'lpx|';
/** The source and the layer of the pinned listings (../pinned.ts). They show with each filter and each layer choice. */
export const PINNED = 'listings-pinned';
/** The filter of the selected layers. -1: no listing is selected. */
export function selectedFilter(id: number | null): unknown[] {
	return ['==', ['to-number', ['get', 'id']], id ?? -1];
}
/** Layers that take a tap, top layer first. */
export const LISTING_CLICK_LAYERS = ['listings-price', 'listings-stacks', 'listings-dots'];

/** The marker colors. They do not change with the theme (the Zillow look). */
export const MARKER = {
	red: '#a50e0e',
	pink: '#f8c9ce',
	pinkText: '#8a1212',
	legacy: '#8a6f5c',
	edge: '#ffffff',
	/** The selected listing: a dark navy pill with a white edge. */
	selected: '#14213d',
	/** The sparkle of a rating of AiR or AiF. */
	ai: '#ffd54a'
} as const;

/** Pill styles: r red, p pink (viewed), l legacy, s selected (dark navy, round 4). */
export type PillStyle = 'r' | 'p' | 'l' | 's';

/**
 * Prefix of the pill image ids: "lp|<style>|<flags>|<emojis>|<label>".
 * flags: n new, f up-rated (favorite), a rated by AiR or AiF only. emojis: the rating emojis, comma separated.
 */
export const PILL_PREFIX = 'lp|';
/** Prefix of the dot icon image ids: "ld|<n or f>|<style>". */
export const DOT_ICON_PREFIX = 'ld|';

export interface Feature {
	type: 'Feature';
	id?: number | string;
	geometry: { type: string; coordinates: unknown } | null;
	properties: Record<string, unknown> | null;
}

export interface FeatureCollection {
	type: 'FeatureCollection';
	features: Feature[];
}

/** MapLibre types GeoJSON data with the geojson package. The API data has the same form. */
export type SourceData = Parameters<GeoJSONSource['setData']>[0];

export interface ListingColors {
	listing: string;
	legacy: string;
	favorite: string;
	cluster: string;
	halo: string;
	text: string;
	labelText: string;
}

/** Short price text for a map pill: 450K, 1.15M, 1M. No dollar sign. An unknown price gives an empty text. */
export function priceLabel(v: unknown): string {
	if (typeof v !== 'number' || !Number.isFinite(v) || v <= 0) return '';
	// 999,500 and more round to 1,000K. Show them as millions.
	if (v >= 999_500) return `${(v / 1_000_000).toFixed(v >= 10_000_000 ? 1 : 2).replace(/\.?0+$/, '')}M`;
	return `${Math.round(v / 1000)}K`;
}

/** True when the list date (YYYY-MM-DD...) is at most NEW_DAYS before today. */
export function isNewListing(listDate: unknown, today: Date = new Date()): boolean {
	if (typeof listDate !== 'string' || listDate.length < 10) return false;
	const t = Date.parse(listDate.slice(0, 10) + 'T00:00:00Z');
	if (!Number.isFinite(t)) return false;
	const day = Date.UTC(today.getFullYear(), today.getMonth(), today.getDate());
	const age = (day - t) / 86_400_000;
	return age >= 0 && age <= NEW_DAYS;
}

/** The most File tabs on one pill. */
export const MAX_TABS = 2;

/**
 * The image id of a pill. ai marks an AI-only rating: with emojis, or with a favorite heart.
 * tabs: the hues of the Files that hold the listing (owner, 2026-11-18). Each one adds "t<hue>" to the flags.
 */
export function pillId(
	style: PillStyle,
	isNew: boolean,
	fav: boolean,
	label: string,
	ai = false,
	emojis: readonly string[] = [],
	tabs: readonly number[] = []
): string {
	const showAi = ai && (fav || emojis.length > 0);
	const t = tabs
		.slice(0, MAX_TABS)
		.map((h) => `t${Math.round(h)}`)
		.join('');
	return `${PILL_PREFIX}${style}|${isNew ? 'n' : ''}${fav ? 'f' : ''}${showAi ? 'a' : ''}${t}|${emojis.join(',')}|${label}`;
}

export interface PillParts {
	style: PillStyle;
	isNew: boolean;
	fav: boolean;
	ai: boolean;
	emojis: string[];
	/** The hues of the File tabs, at most MAX_TABS. */
	tabs: number[];
	label: string;
}

/** Read a pill image id. Returns null for another id. */
export function parsePillId(id: string): PillParts | null {
	if (!id.startsWith(PILL_PREFIX)) return null;
	const [style, flags, emojis, ...rest] = id.slice(PILL_PREFIX.length).split('|');
	if (style !== 'r' && style !== 'p' && style !== 'l') return null;
	if (flags === undefined || emojis === undefined || !rest.length) return null;
	const tabs = [...flags.matchAll(/t(\d{1,3})/g)].map((m) => Number(m[1]) % 360).slice(0, MAX_TABS);
	const letters = flags.replace(/t\d{1,3}/g, '');
	return {
		style,
		isNew: letters.includes('n'),
		fav: letters.includes('f'),
		ai: letters.includes('a'),
		emojis: emojis.split(',').filter(Boolean).slice(0, 2),
		tabs,
		label: rest.join('|')
	};
}

/** Return the stack key of a point feature, or null for a feature with no point. */
export function stackKey(f: Feature): string | null {
	const c = f.geometry?.type === 'Point' ? (f.geometry.coordinates as number[]) : null;
	if (!c || c.length < 2 || !Number.isFinite(c[0]) || !Number.isFinite(c[1])) return null;
	return `${c[0].toFixed(STACK_DECIMALS)},${c[1].toFixed(STACK_DECIMALS)}`;
}

export function featureId(f: Feature): number {
	return Number(f.id ?? f.properties?.id);
}

/**
 * Add the map properties to each listing: stack_key, stack_n, stack_rank, price_label, fav, viewed, is_new,
 * style, rating_emojis, pill, dot_icon and rank.
 * The first listing of a stack (stack_rank 0) carries the stack dot. The others draw nothing alone.
 * An up-rated listing (fav) in a stack is the first listing of the stack.
 * rank is the draw order of the pills: plain first, then new, then up-rated listings on top.
 * ratings: the rating marks of each listing (ratings.ts pillRatings), or a plain set of favorite ids.
 * aiOnly: with a plain set, the favorites that only AiR or AiF set. Their heart has a small sparkle (fav_ai).
 * fileTabs: the hues of the Files that hold each listing (lib/files/listingFiles.ts). The pill gets a tab for each.
 */
export function prepareListings(
	fc: FeatureCollection,
	ratings: ReadonlySet<number> | ReadonlyMap<number, PillRating>,
	viewed: ReadonlySet<number> = new Set(),
	today: Date = new Date(),
	aiOnly: ReadonlySet<number> = new Set(),
	fileTabs: ReadonlyMap<number, readonly number[]> = new Map()
): FeatureCollection {
	const marks = ratings instanceof Map ? (ratings as ReadonlyMap<number, PillRating>) : null;
	const isFav = (id: number) => (marks ? marks.get(id)?.up === true : (ratings as ReadonlySet<number>).has(id));
	const groups = new Map<string, { n: number; fav: boolean }>();
	for (const f of fc.features) {
		const key = stackKey(f);
		if (!key) continue;
		const g = groups.get(key) ?? { n: 0, fav: false };
		g.n++;
		if (isFav(featureId(f))) g.fav = true;
		groups.set(key, g);
	}
	const head = new Map<string, number>();
	const features: Feature[] = [];
	const ordered = [...fc.features].sort((a, b) => Number(isFav(featureId(b))) - Number(isFav(featureId(a))));
	for (const f of ordered) {
		const key = stackKey(f);
		if (!key) continue;
		const r = head.get(key) ?? 0;
		head.set(key, r + 1);
		const id = featureId(f);
		const fav = isFav(id);
		const mark = marks?.get(id);
		const emojis = mark?.emojis ?? [];
		const ai = marks ? mark?.ai === true : fav && aiOnly.has(id);
		const seen = viewed.has(id);
		const isNew = isNewListing(f.properties?.list_date, today);
		const price = typeof f.properties?.list_price === 'number' ? (f.properties.list_price as number) : 0;
		const label = priceLabel(f.properties?.list_price);
		const style: PillStyle = seen ? 'p' : f.properties?.legacy === true ? 'l' : 'r';
		features.push({
			type: 'Feature',
			id,
			geometry: f.geometry,
			properties: {
				...(f.properties ?? {}),
				id,
				stack_key: key,
				stack_n: groups.get(key)?.n ?? 1,
				stack_rank: r,
				price_label: label,
				fav,
				fav_ai: fav && ai,
				viewed: seen,
				is_new: isNew,
				style,
				rating_emojis: emojis.join(''),
				file_tabs: (fileTabs.get(id) ?? []).length,
				pill: label ? pillId(style, isNew, fav, label, ai, emojis, fileTabs.get(id) ?? []) : '',
				dot_icon: fav ? `${DOT_ICON_PREFIX}${ai ? 'a' : 'f'}|${style}` : isNew ? `${DOT_ICON_PREFIX}n|${style}` : '',
				rank: pillRank(fav, price, isNew)
			}
		});
	}
	return { type: 'FeatureCollection', features };
}

/** Draw order of a price pill. A higher value draws later, so on top: up-rated, then new, then the lower prices. */
export function pillRank(fav: boolean, price: number, isNew = false): number {
	const p = Number.isFinite(price) && price > 0 ? Math.min(price, 99_999_999) : 0;
	return (fav ? 200_000_000 : isNew ? 100_000_000 : 0) + (99_999_999 - p);
}

/** Return the ids of the listings in one stack. An up-rated listing comes first. */
export function stackIds(fc: FeatureCollection, key: string): number[] {
	return fc.features.filter((f) => f.properties?.stack_key === key).map(featureId);
}

/** The source of the listings. It has no cluster option: the map shows each listing as a dot. */
export function listingSource(data: FeatureCollection) {
	return { type: 'geojson' as const, data: data as SourceData, cluster: false };
}

const STACK_HEAD = ['==', ['get', 'stack_rank'], 0];
const IS_STACK = ['>', ['get', 'stack_n'], 1];
const SINGLE = ['==', ['get', 'stack_n'], 1];
const HAS_PILL = ['!=', ['get', 'pill'], ''];
const STYLE_COLOR = ['match', ['get', 'style'], 'p', MARKER.pink, 'l', MARKER.legacy, MARKER.red];

function zoomStops(stops: [number, number][]): unknown[] {
	return ['interpolate', ['linear'], ['zoom'], ...stops.flat()];
}

/** 1 below PRICE_ZOOM. From PRICE_ZOOM: 0 for a single listing with a pill (the pill marks the point). */
const DOT_OPACITY = ['step', ['zoom'], 1, PRICE_ZOOM, ['case', ['all', SINGLE, HAS_PILL], 0, 1]];

/** The layer specs of the listings, bottom layer first. */
export function listingLayerSpecs(visible: boolean, colors: ListingColors): Record<string, unknown>[] {
	const visibility = visible ? 'visible' : 'none';
	return [
		{
			id: 'listings-dots',
			type: 'circle',
			source: LISTINGS,
			filter: STACK_HEAD,
			layout: { visibility },
			paint: {
				'circle-color': STYLE_COLOR,
				'circle-radius': zoomStops(DOT_RADIUS_STOPS),
				'circle-stroke-color': MARKER.edge,
				'circle-stroke-width': zoomStops([
					[6, 0.75],
					[10, 1.25],
					[13, 1.75]
				]),
				'circle-opacity': DOT_OPACITY,
				'circle-stroke-opacity': DOT_OPACITY
			}
		},
		{
			id: 'listings-dot-icons',
			type: 'symbol',
			source: LISTINGS,
			minzoom: DOT_ICON_ZOOM,
			maxzoom: PRICE_ZOOM,
			filter: ['all', STACK_HEAD, ['!=', ['get', 'dot_icon'], '']],
			layout: {
				visibility,
				'icon-image': ['get', 'dot_icon'],
				'icon-size': zoomStops([
					[DOT_ICON_ZOOM, 0.7],
					[PRICE_ZOOM, 1]
				]),
				'icon-allow-overlap': true,
				'icon-ignore-placement': true
			}
		},
		{
			id: 'listings-stacks',
			type: 'circle',
			source: LISTINGS,
			minzoom: PRICE_ZOOM,
			filter: ['all', STACK_HEAD, IS_STACK],
			layout: { visibility },
			paint: {
				'circle-color': STYLE_COLOR,
				'circle-radius': ['step', ['get', 'stack_n'], 11, 10, 13, 50, 15],
				'circle-stroke-color': MARKER.edge,
				'circle-stroke-width': 2
			}
		},
		{
			id: 'listings-stack-count',
			type: 'symbol',
			source: LISTINGS,
			minzoom: PRICE_ZOOM,
			filter: ['all', STACK_HEAD, IS_STACK],
			layout: {
				visibility,
				'text-field': ['to-string', ['get', 'stack_n']],
				'text-font': ['Noto Sans Regular'],
				'text-size': 12,
				'text-allow-overlap': true
			},
			paint: { 'text-color': ['match', ['get', 'style'], 'p', MARKER.pinkText, colors.text] }
		},
		// Round 4: the selected listing. The pulse ring, then the large pill. Both show at each zoom, on top.
		{
			id: 'listings-selected-pulse',
			type: 'circle',
			source: LISTINGS,
			filter: selectedFilter(null),
			layout: { visibility },
			paint: {
				'circle-color': MARKER.selected,
				'circle-radius': 10,
				'circle-opacity': 0,
				'circle-stroke-color': MARKER.selected,
				'circle-stroke-width': 3,
				'circle-stroke-opacity': 0
			}
		},
		{
			id: 'listings-price',
			type: 'symbol',
			source: LISTINGS,
			minzoom: PRICE_ZOOM,
			filter: ['all', STACK_HEAD, SINGLE, HAS_PILL],
			layout: {
				visibility,
				// Each pill shows. A higher rank draws on top.
				'symbol-sort-key': ['get', 'rank'],
				'icon-image': ['get', 'pill'],
				// The pointer tip of the pill is the point of the listing.
				'icon-anchor': 'bottom',
				'icon-allow-overlap': true,
				'icon-ignore-placement': true
			}
		},
		{
			id: 'listings-selected',
			type: 'symbol',
			source: LISTINGS,
			filter: selectedFilter(null),
			layout: {
				visibility,
				'icon-image': ['concat', SELECTED_PREFIX, ['coalesce', ['get', 'price_label'], '']],
				'icon-size': 1.4,
				'icon-anchor': 'bottom',
				'icon-allow-overlap': true,
				'icon-ignore-placement': true,
				'symbol-sort-key': 1_000_000_000
			}
		}
	];
}

// --------------------------------------------------------------------------------------- marker images

const RATIO = 2;
const FONT = '700 13px system-ui, -apple-system, "Segoe UI", Roboto, sans-serif';
const FONT_NEW = '700 12px system-ui, -apple-system, "Segoe UI", Roboto, sans-serif';
/** The rating emojis on a pill: small, from the color emoji font of the system. */
const FONT_EMOJI = '12px "Apple Color Emoji", "Segoe UI Emoji", "Noto Color Emoji", sans-serif';
/** Pill size in CSS pixels. emoji: the width of one rating emoji. */
export const PILL = { line: 24, twoLine: 39, padX: 10, pointer: 6, pointerHalf: 5, icon: 12, emoji: 14, gap: 3, radius: 12 } as const;

/** The width in CSS pixels of the icons before the price: the rating emojis (or the heart) and the sparkle. */
function iconsWidth(isNew: boolean, fav: boolean, emojiCount: number): number {
	const rating = emojiCount > 0 ? emojiCount * PILL.emoji + PILL.gap : fav ? PILL.icon + PILL.gap : 0;
	return rating + (isNew ? PILL.icon + PILL.gap : 0);
}

const HEART = 'M8 14.2s-5.6-3.4-5.6-7.3C2.4 4.6 4 3.2 5.7 3.2c1 0 1.8.5 2.3 1.3.5-.8 1.3-1.3 2.3-1.3 1.7 0 3.3 1.4 3.3 3.7 0 3.9-5.6 7.3-5.6 7.3z';
const SPARKLE = 'M6.5 1.5L8.4 5.1 12 7 8.4 8.9 6.5 12.5 4.6 8.9 1 7 4.6 5.1zM12.6 9.4l.9 1.7 1.7.9-1.7.9-.9 1.7-.9-1.7-1.7-.9 1.7-.9z';

/** Width and height of a pill in CSS pixels. measure gives the text width. */
export function pillSize(
	label: string,
	isNew: boolean,
	fav: boolean,
	measure: (text: string, font: string) => number,
	emojiCount = 0
): { w: number; h: number; body: number } {
	const icons = iconsWidth(isNew, fav, emojiCount);
	const priceW = measure(label, FONT) + icons;
	const newW = isNew ? measure('New', FONT_NEW) : 0;
	const w = Math.ceil(Math.max(priceW, newW) + 2 * PILL.padX);
	const body = isNew ? PILL.twoLine : PILL.line;
	return { w: Math.max(w, 2 * PILL.radius + 2 * PILL.pointerHalf), h: body + PILL.pointer, body };
}

function canvas2d(w: number, h: number): CanvasRenderingContext2D | null {
	if (typeof document === 'undefined') return null;
	const c = document.createElement('canvas');
	c.width = Math.ceil(w * RATIO);
	c.height = Math.ceil(h * RATIO);
	const ctx = c.getContext('2d');
	if (!ctx) return null;
	ctx.scale(RATIO, RATIO);
	return ctx;
}

function drawIcon(ctx: CanvasRenderingContext2D, path: string, x: number, y: number, size: number, color: string): void {
	ctx.save();
	ctx.translate(x, y);
	ctx.scale(size / 16, size / 16);
	ctx.fillStyle = color;
	ctx.fill(new Path2D(path));
	ctx.restore();
}

/** The File tab of a pill: out is the part left of the body, h the height, step the offset of a second tab. */
export const TAB = { out: 6, under: 6, h: 10, step: 7, top: 2 } as const;

/**
 * Draw the File tabs: small folder-tab notches in the File colors at the left of the pill body.
 * The first File is the front tab. A second File shows as a tab below and behind it.
 */
function drawTabs(ctx: CanvasRenderingContext2D, hues: readonly number[]): void {
	for (let i = hues.length - 1; i >= 0; i--) {
		const y = TAB.top + i * TAB.step;
		const x = 0.75;
		const wTab = TAB.out + TAB.under;
		const r = 3;
		ctx.beginPath();
		ctx.moveTo(x + wTab, y);
		ctx.lineTo(x + r, y);
		ctx.arcTo(x, y, x, y + r, r);
		ctx.lineTo(x, y + TAB.h - r);
		ctx.arcTo(x, y + TAB.h, x + r, y + TAB.h, r);
		ctx.lineTo(x + wTab, y + TAB.h);
		ctx.closePath();
		ctx.fillStyle = `hsl(${hues[i]} 62% 52%)`;
		ctx.fill();
		ctx.lineWidth = 1.25;
		ctx.strokeStyle = MARKER.edge;
		ctx.stroke();
	}
}

/** Draw one pill: a rounded body with a white edge, a pointer at the bottom middle, the icons and the text. */
export function pillImage(
	style: PillStyle,
	isNew: boolean,
	fav: boolean,
	label: string,
	ai = false,
	emojis: readonly string[] = [],
	tabs: readonly number[] = [],
	dashed = false
): { data: ImageData; w: number; h: number } | null {
	const probe = canvas2d(1, 1);
	if (!probe) return null;
	const measure = (t: string, font: string) => {
		probe.font = font;
		return probe.measureText(t).width;
	};
	const { w, h, body } = pillSize(label, isNew, fav, measure, emojis.length);
	// The File tabs stick out at the left. The image grows on both sides, so the pointer stays in the middle.
	const ox = tabs.length ? TAB.out : 0;
	const full = w + 2 * ox;
	const ctx = canvas2d(full, h);
	if (!ctx) return null;
	if (ox) {
		drawTabs(ctx, tabs.slice(0, MAX_TABS));
		ctx.translate(ox, 0);
	}
	const fill = style === 'p' ? MARKER.pink : style === 'l' ? MARKER.legacy : style === 's' ? MARKER.selected : MARKER.red;
	const ink = style === 'p' ? MARKER.pinkText : '#ffffff';
	const inset = 1;
	const r = Math.min(PILL.radius, body / 2) - inset;
	const mid = w / 2;
	const bottom = body - inset;
	ctx.beginPath();
	ctx.moveTo(inset + r, inset);
	ctx.lineTo(w - inset - r, inset);
	ctx.arcTo(w - inset, inset, w - inset, inset + r, r);
	ctx.lineTo(w - inset, bottom - r);
	ctx.arcTo(w - inset, bottom, w - inset - r, bottom, r);
	ctx.lineTo(mid + PILL.pointerHalf, bottom);
	ctx.lineTo(mid, h - inset);
	ctx.lineTo(mid - PILL.pointerHalf, bottom);
	ctx.lineTo(inset + r, bottom);
	ctx.arcTo(inset, bottom, inset, bottom - r, r);
	ctx.lineTo(inset, inset + r);
	ctx.arcTo(inset, inset, inset + r, inset, r);
	ctx.closePath();
	ctx.fillStyle = fill;
	// A pinned listing that the filters hide: a lighter body and a dashed edge.
	if (dashed) ctx.globalAlpha = 0.72;
	ctx.fill();
	ctx.globalAlpha = 1;
	ctx.lineWidth = style === 's' ? 2.5 : 1.5;
	ctx.strokeStyle = MARKER.edge;
	if (dashed) ctx.setLineDash([4, 3]);
	ctx.stroke();
	ctx.setLineDash([]);

	ctx.fillStyle = ink;
	ctx.textBaseline = 'middle';
	const icons = iconsWidth(isNew, fav, emojis.length);
	ctx.font = FONT;
	const priceW = ctx.measureText(label).width + icons;
	const lineY = isNew ? body - PILL.line / 2 - 2 : body / 2;
	if (isNew) {
		ctx.font = FONT_NEW;
		ctx.textAlign = 'center';
		ctx.fillText('New', mid, 12);
	}
	let x = mid - priceW / 2;
	if (emojis.length) {
		// The rating emojis. A rating of AiR or AiF only gets a small sparkle at the top right.
		ctx.font = FONT_EMOJI;
		ctx.textAlign = 'center';
		for (const e of emojis) {
			ctx.fillText(e, x + PILL.emoji / 2, lineY + 1);
			x += PILL.emoji;
		}
		if (ai) drawIcon(ctx, SPARKLE, x - 6, lineY - PILL.icon / 2 - 4, 8, MARKER.ai);
		x += PILL.gap;
		ctx.fillStyle = ink;
	} else if (fav) {
		drawIcon(ctx, HEART, x, lineY - PILL.icon / 2, PILL.icon, ink);
		// A favorite of AiR or AiF only: a small sparkle at the top right of the heart.
		if (ai) drawIcon(ctx, SPARKLE, x + PILL.icon - 5, lineY - PILL.icon / 2 - 4, 8, MARKER.ai);
		x += PILL.icon + PILL.gap;
	}
	if (isNew) {
		drawIcon(ctx, SPARKLE, x, lineY - PILL.icon / 2, PILL.icon, ink);
		x += PILL.icon + PILL.gap;
	}
	ctx.font = FONT;
	ctx.textAlign = 'left';
	ctx.fillText(label, x, lineY + 0.5);
	return { data: ctx.getImageData(0, 0, Math.ceil(full * RATIO), Math.ceil(h * RATIO)), w: full, h };
}

/** Draw the tiny icon of a dot: a heart (f), a heart of AiR or AiF (a) or a sparkle (n). White on red, dark red on pink. */
export function dotIconImage(kind: 'n' | 'f' | 'a', style: PillStyle): ImageData | null {
	const size = 9;
	const ctx = canvas2d(size, size);
	if (!ctx) return null;
	const ink = style === 'p' ? MARKER.pinkText : '#ffffff';
	drawIcon(ctx, kind === 'n' ? SPARKLE : HEART, 0, 0, size, ink);
	if (kind === 'a') drawIcon(ctx, SPARKLE, 5, -1, 5, MARKER.ai);
	return ctx.getImageData(0, 0, size * RATIO, size * RATIO);
}

const withImages = new WeakSet<MapLibreMap>();

/** Draw a marker image when the map asks for it. MapLibre 6 calls the resolver for each missing image id. */
export function watchMarkerImages(map: MapLibreMap): void {
	if (withImages.has(map)) return;
	withImages.add(map);
	map.setMissingStyleImageResolver((id: string) => {
		if (map.hasImage(id)) return;
		if (id.startsWith(PINNED_PREFIX)) {
			const img = pillImage('s', false, false, id.slice(PINNED_PREFIX.length) || '•', false, [], [], true);
			if (img) map.addImage(id, img.data, { pixelRatio: RATIO });
			return;
		}
		if (id.startsWith(SELECTED_PREFIX)) {
			const img = pillImage('s', false, false, id.slice(SELECTED_PREFIX.length) || '•');
			if (img) map.addImage(id, img.data, { pixelRatio: RATIO });
			return;
		}
		const pill = parsePillId(id);
		if (pill) {
			const img = pillImage(pill.style, pill.isNew, pill.fav, pill.label, pill.ai, pill.emojis, pill.tabs);
			if (img) map.addImage(id, img.data, { pixelRatio: RATIO });
			return;
		}
		if (id.startsWith(DOT_ICON_PREFIX)) {
			const [kind, style] = id.slice(DOT_ICON_PREFIX.length).split('|');
			if ((kind === 'n' || kind === 'f' || kind === 'a') && (style === 'r' || style === 'p' || style === 'l')) {
				const img = dotIconImage(kind, style);
				if (img) map.addImage(id, img, { pixelRatio: RATIO });
			}
		}
	});
}

/** Add the listing source, the image listener and the layers. Call this after each style load, because setStyle removes them. */
export function addListingLayers(map: MapLibreMap, data: FeatureCollection, visible: boolean, colors: ListingColors): void {
	if (!map.getSource(LISTINGS)) map.addSource(LISTINGS, listingSource(data));
	watchMarkerImages(map);
	if (!map.getLayer('listings-dots')) for (const spec of listingLayerSpecs(visible, colors)) map.addLayer(spec as never);
	addPinnedLayer(map);
}

/** The layer of the pinned listings, below the selected pill. The selected one is large, as the selected pill. */
function addPinnedLayer(map: MapLibreMap): void {
	if (!map.getSource(PINNED)) map.addSource(PINNED, listingSource({ type: 'FeatureCollection', features: [] }));
	if (map.getLayer(PINNED)) return;
	map.addLayer(
		{
			id: PINNED,
			type: 'symbol',
			source: PINNED,
			layout: {
				'icon-image': ['concat', PINNED_PREFIX, ['coalesce', ['get', 'price_label'], '']],
				'icon-size': ['case', ['==', ['get', 'pin_selected'], true], 1.4, 1],
				'icon-anchor': 'bottom',
				'icon-allow-overlap': true,
				'icon-ignore-placement': true,
				'symbol-sort-key': ['case', ['==', ['get', 'pin_selected'], true], 1, 0]
			}
		},
		map.getLayer('listings-selected') ? 'listings-selected' : undefined
	);
}

export function setPinnedData(map: MapLibreMap, data: FeatureCollection): void {
	(map.getSource(PINNED) as GeoJSONSource | undefined)?.setData(data as SourceData);
}
