// The Files store (AIR-PLAN 3.2 and 3.4, floating layout of the owner, 2026-11-18).
// openId is the File that shows in the floating File window. null: no File is open.
// hidden: the File stays open but does not show (a listing covers it on a phone). It shows again later.
// tiles: the File list of the tile stack. The map search finds Files by title in it.
// A deep link /?file=<id> opens the File (fromLocation).
import type { FileTile } from './api';

let openId = $state<number | null>(null);
let version = $state(0);
let hidden = $state(false);
let aifId = $state<number | null>(null);
let expanded = $state(false);
let tiles = $state<FileTile[]>([]);
let pulled = $state<number[]>([]);
/** The File page (/file/<id>) opens a File in its own tab by a URL change. null: the map. */
let opener: ((id: number) => void) | null = null;

/** The Files part of the Filter panel (owner, 2026-11-18): show by visit, and the order of the tiles. */
export type FilesShow = 'all' | 'todo' | 'visited';
export type FilesSort = 'recent' | 'todo' | 'visited';
const FILTER_KEY = 'scout.filesFilter';
let show = $state<FilesShow>('all');
let sort = $state<FilesSort>('recent');

function saveFilter(): void {
	try {
		localStorage.setItem(FILTER_KEY, JSON.stringify({ show, sort }));
	} catch {
		// The choice applies to this page view only.
	}
}

/** Read the Files filter of this browser. The tile stack calls it on start. */
export function loadFilesFilter(): void {
	try {
		const saved = JSON.parse(localStorage.getItem(FILTER_KEY) ?? 'null');
		if (saved && ['all', 'todo', 'visited'].includes(saved.show)) show = saved.show;
		if (saved && ['recent', 'todo', 'visited'].includes(saved.sort)) sort = saved.sort;
	} catch {
		// The filter starts at "All" and "Recent".
	}
}

/** Return the tiles to show: filter by visit, then sort. Only a server with the visit field filters. */
export function shownTiles(list: FileTile[], s: FilesShow, o: FilesSort): FileTile[] {
	const visitField = list.some((t) => t.visited_at === null || typeof t.visited_at === 'string');
	if (!visitField) return list;
	let out = s === 'all' ? list : list.filter((t) => (s === 'visited') === !!t.visited_at);
	if (o !== 'recent') {
		const first = o === 'visited';
		out = [...out].sort((a, b) => Number(!!b.visited_at === first) - Number(!!a.visited_at === first));
	}
	return out;
}

/** Return the File id of a ?file=<id> query, or null. */
export function fileIdFromSearch(search: string): number | null {
	const match = /[?&]file=([1-9][0-9]{0,15})(?:[&#]|$)/.exec(search);
	return match ? Number(match[1]) : null;
}

export const filesStore = {
	get visitShow(): FilesShow {
		return show;
	},
	set visitShow(value: FilesShow) {
		show = value;
		saveFilter();
	},
	get visitSort(): FilesSort {
		return sort;
	},
	set visitSort(value: FilesSort) {
		sort = value;
		saveFilter();
	},
	/** The count of Files filter choices that are not the default. The Filter button badge adds it. */
	get filterCount(): number {
		return Number(show !== 'all') + Number(sort !== 'recent');
	},
	get openId(): number | null {
		return openId;
	},
	/** True when a File window shows on the map. */
	get shown(): boolean {
		return openId !== null && !hidden;
	},
	/** A counter that grows on each refresh() call. The tile stack loads its tiles again when it changes. */
	get version(): number {
		return version;
	},
	/** The File that opens with its AiF thread out (a handoff from AiR). null: none. */
	get aifId(): number | null {
		return aifId;
	},
	/** The open File fills the map, with AiF next to it. */
	get expanded(): boolean {
		return expanded;
	},
	set expanded(value: boolean) {
		expanded = value;
	},
	/** The Files of the selected listing. Their tiles slide half out of the stack. */
	get pulled(): number[] {
		return pulled;
	},
	set pulled(value: number[]) {
		if (value.length !== pulled.length || value.some((v, i) => v !== pulled[i])) pulled = value;
	},
	get tiles(): FileTile[] {
		return tiles;
	},
	set tiles(value: FileTile[]) {
		tiles = value;
	},
	/** The File page sets its own opener. null gives the map back. */
	setOpener(fn: ((id: number) => void) | null): void {
		opener = fn;
	},
	/** Open a File. aif: also open its AiF thread. */
	open(id: number, aif = false): void {
		if (opener) {
			opener(id);
			return;
		}
		hidden = false;
		openId = id;
		aifId = aif ? id : null;
	},
	close(): void {
		openId = null;
		hidden = false;
		expanded = false;
	},
	/** Hide the File window. The File stays open and shows again with show(). */
	hide(): void {
		hidden = true;
		expanded = false;
	},
	show(): void {
		hidden = false;
	},
	refresh(): void {
		version += 1;
	},
	/** Open the File of a ?file=<id> query. */
	fromLocation(search: string = location.search): void {
		const id = fileIdFromSearch(search);
		if (id !== null) this.open(id);
	}
};
