// The map scope of AiR (AIR-PLAN 3.2). Owner: stream S5 (Map).
// The map writes the scope on each move, filter, layer or selection change. AiR sends snapshot() with
// each message. The map listens to mapCommands, so AiR and the Files drawer can move the map.
import type { CameraRequest } from '../map/types';

export type ScopeMode = 'view' | 'saved_area' | 'all';

export interface MapScope {
	/** UI default: 'saved_area' when a saved area is selected, else 'view'. */
	mode: ScopeMode;
	/** West, south, east, north. */
	bounds: [number, number, number, number] | null;
	zoom: number | null;
	saved_area_id: number | null;
	saved_area_name: string | null;
	/** West, south, east, north of the selected Saved Area. AiR gets it as the box of the focus. */
	saved_area_bounds?: [number, number, number, number] | null;
	/** The filtered listings in the bounds, at most MAX_VISIBLE_IDS. */
	visible_listing_ids: number[];
	visible_listing_total: number;
	/** 'listings', 'campgrounds', 'events', 'cat:<key>', 'clusters'. */
	layers: string[];
	/** The ListingFilters of lib/listing/filters.ts. */
	filters: Record<string, unknown>;
	selected: { type: 'listing' | 'place' | 'event' | 'cluster'; id: number | string } | null;
}

export const MAX_VISIBLE_IDS = 500;

export function emptyScope(): MapScope {
	return {
		mode: 'view',
		bounds: null,
		zoom: null,
		saved_area_id: null,
		saved_area_name: null,
		saved_area_bounds: null,
		visible_listing_ids: [],
		visible_listing_total: 0,
		layers: [],
		filters: {},
		selected: null
	};
}

let current = $state<MapScope>(emptyScope());

export const mapScope = {
	get current(): MapScope {
		return current;
	},
	set(patch: Partial<MapScope>): void {
		const next = { ...current, ...patch };
		if (next.visible_listing_ids.length > MAX_VISIBLE_IDS) {
			next.visible_listing_ids = next.visible_listing_ids.slice(0, MAX_VISIBLE_IDS);
		}
		current = next;
	},
	/** A plain copy for a request body. */
	snapshot(): MapScope {
		return $state.snapshot(current) as MapScope;
	}
};

export type MapCommand =
	| { kind: 'flyTo'; camera: CameraRequest }
	| { kind: 'selectListing'; id: number; fromFile?: boolean }
	| { kind: 'areaSaved'; id: number };

// The listeners are not reactive state. A plain array is enough.
let listeners: ((cmd: MapCommand) => void)[] = [];

function emit(cmd: MapCommand): void {
	for (const fn of listeners) fn(cmd);
}

export const mapCommands = {
	flyTo(camera: CameraRequest): void {
		emit({ kind: 'flyTo', camera });
	},
	/** fromFile: a link in an open File (round 4). The File stays open and the map moves only when needed. */
	selectListing(id: number, fromFile = false): void {
		emit({ kind: 'selectListing', id, fromFile });
	},
	/** AiR or AiF saved a Saved Area. The map loads the areas again and shows the new one. */
	areaSaved(id: number): void {
		emit({ kind: 'areaSaved', id });
	},
	/** Listen to the commands. Returns the function that stops listening. */
	on(fn: (cmd: MapCommand) => void): () => void {
		listeners = [...listeners, fn];
		return () => {
			listeners = listeners.filter((l) => l !== fn);
		};
	}
};
