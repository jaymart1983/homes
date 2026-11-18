// Layer chips by group (PLAN.md section 9.3, work package UI-02).
//
// Groups: Homes, Daily life, Events, Outdoors, Reference. The place categories come from
// GET /api/place-categories, so a new category gets a chip with no code change.
// S5 (AiR rebuild): the layer sheet is the only place that turns a layer on or off. It also lists the amenity
// clusters, the price heat and the optional layers. Each layer that is on gets a pill on the map.
// The Reference group shows a note when the server has no optional layer.
// The browser keeps the choice of the person (localStorage). Storage can fail. Each read has a default.
import { checkCustom, dayIn, presetWindow, type EventWindow, type WindowPreset } from '../../place/dates';

export type GroupKey = 'homes' | 'daily_life' | 'events' | 'outdoors' | 'reference';

export interface LayerChip {
	/** "listings", "campgrounds", "events", "cat:<category key>", "clusters", "heat" or "opt:<layer key>". */
	key: string;
	label: string;
	count: number | null;
	on: boolean;
	disabled: boolean;
	color?: string;
}

export interface LayerGroup {
	key: GroupKey;
	label: string;
	chips: LayerChip[];
	/** A short value under the group, for example "Not built yet". */
	note?: string;
	/** The explanation of the note. The sheet shows it as a tooltip (owner rule: short UI text). */
	hint?: string;
}

export interface CategoryInfo {
	key: string;
	label: string;
	layer_group: string;
	count: number;
}

export interface PlaceLayerPrefs {
	categories: string[];
	events: boolean;
	hideClosed: boolean;
	/** Show the places of the location class suspect (hidden by default). */
	showUnverified?: boolean;
	preset: WindowPreset;
	from?: string;
	to?: string;
}

const STORE_KEY = 'scout.placeLayers';
const PRESETS: WindowPreset[] = ['today', 'weekend', 'week', 'month', 'custom'];
const CATEGORY_RE = /^[a-z][a-z0-9_]{0,31}$/;

/** Plural labels for the chips. Another category uses its label from the API. */
const CHIP_LABEL: Record<string, string> = {
	restaurant: 'Restaurants',
	fast_food: 'Fast food',
	coffee: 'Coffee',
	bar: 'Bars',
	wine_bar: 'Wine bars',
	brewery: 'Breweries',
	winery: 'Wineries',
	distillery: 'Distilleries',
	grocery: 'Grocery',
	shopping: 'Shopping',
	entertainment: 'Entertainment',
	park: 'Parks',
	other: 'Other places'
};

/** The campground category has its own layer. The venue category shows through the event layer. */
const OWN_LAYER = new Set(['campground', 'venue']);

export const DEFAULT_PREFS: PlaceLayerPrefs = { categories: [], events: false, hideClosed: false, preset: 'month' };

export function readPrefs(): PlaceLayerPrefs {
	try {
		const raw = JSON.parse(localStorage.getItem(STORE_KEY) ?? 'null');
		if (!raw || typeof raw !== 'object') return { ...DEFAULT_PREFS };
		return {
			categories: Array.isArray(raw.categories) ? raw.categories.filter((c: unknown) => typeof c === 'string' && CATEGORY_RE.test(c)) : [],
			events: raw.events === true,
			hideClosed: raw.hideClosed === true,
			showUnverified: raw.showUnverified === true,
			preset: PRESETS.includes(raw.preset) ? raw.preset : 'month',
			from: typeof raw.from === 'string' ? raw.from : undefined,
			to: typeof raw.to === 'string' ? raw.to : undefined
		};
	} catch {
		return { ...DEFAULT_PREFS };
	}
}

export function writePrefs(p: PlaceLayerPrefs): void {
	try {
		localStorage.setItem(STORE_KEY, JSON.stringify(p));
	} catch {
		// The choice applies to this page view only.
	}
}

/** Return the event window of the saved choice. A preset window starts on the current Denver day. */
export function windowOf(p: PlaceLayerPrefs, now: Date = new Date()): EventWindow {
	const today = dayIn(now);
	if (p.preset === 'custom' && p.from && p.to) return checkCustom(p.from, p.to);
	return presetWindow(p.preset === 'custom' ? 'month' : p.preset, today);
}

export function chipLabel(c: CategoryInfo): string {
	return CHIP_LABEL[c.key] ?? c.label;
}

/** Return true when the category has a chip in the Daily life or Outdoors group. */
export function hasPlaceChip(c: CategoryInfo): boolean {
	return !OWN_LAYER.has(c.key) && (c.layer_group === 'daily_life' || c.layer_group === 'outdoors');
}

export interface GroupInput {
	categories: CategoryInfo[];
	prefs: PlaceLayerPrefs;
	listings: { on: boolean; count: number };
	campgrounds: { on: boolean; count: number };
	events: { count: number | null };
	colors: (key: string) => string;
	/** AI-11b amenity clusters. */
	clusters?: { on: boolean; count: number | null; color?: string };
	/** OPT-HEAT. Only when the server switch is on. */
	heat?: { enabled: boolean; on: boolean };
	/** OPT-LAYERS that the server lists. */
	optional?: { key: string; label: string; on: boolean }[];
}

export function buildGroups(i: GroupInput): LayerGroup[] {
	const on = new Set(i.prefs.categories);
	const chip = (c: CategoryInfo): LayerChip => ({
		key: `cat:${c.key}`,
		label: chipLabel(c),
		count: c.count,
		on: on.has(c.key),
		disabled: c.count === 0 && !on.has(c.key),
		color: i.colors(c.key)
	});
	const daily = i.categories.filter((c) => hasPlaceChip(c) && c.layer_group === 'daily_life').map(chip);
	const outdoors = i.categories.filter((c) => hasPlaceChip(c) && c.layer_group === 'outdoors').map(chip);
	return [
		{
			key: 'homes',
			label: 'Homes',
			chips: [
				{ key: 'listings', label: 'Listings', count: i.listings.count, on: i.listings.on, disabled: false },
				...(i.heat?.enabled ? [{ key: 'heat', label: 'Price heat', count: null, on: i.heat.on, disabled: false }] : [])
			]
		},
		{
			key: 'daily_life',
			label: 'Daily life',
			chips: [
				...daily,
				...(i.clusters
					? [{ key: 'clusters', label: 'Clusters', count: i.clusters.on ? i.clusters.count : null, on: i.clusters.on, disabled: false, color: i.clusters.color }]
					: [])
			],
			note: daily.length ? undefined : 'No places yet',
			hint: daily.length ? undefined : 'The Overture and OSM place loads fill this group.'
		},
		{
			key: 'events',
			label: 'Events',
			chips: [{ key: 'events', label: 'Events', count: i.prefs.events ? i.events.count : null, on: i.prefs.events, disabled: false }]
		},
		{
			key: 'outdoors',
			label: 'Outdoors',
			chips: [
				{ key: 'campgrounds', label: 'Campgrounds', count: i.campgrounds.count, on: i.campgrounds.on, disabled: false },
				...outdoors
			]
		},
		{
			key: 'reference',
			label: 'Reference',
			chips: (i.optional ?? []).map((o) => ({ key: `opt:${o.key}`, label: o.label, count: null, on: o.on, disabled: false })),
			note: i.optional?.length ? undefined : 'Not built yet',
			hint: i.optional?.length ? undefined : 'Parcels, hazards and rail come in a later package.'
		}
	];
}

/** Count the chips that are on in the place and event groups (for the "Layers" chip text). */
export function placeLayersOn(p: PlaceLayerPrefs): number {
	return p.categories.length + (p.events ? 1 : 0);
}
