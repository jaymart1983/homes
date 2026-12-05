// The widths of the side panels that a person can drag (owner, 2026-11-18): the File window, the listing panel
// and the AiR chat. The first widths are the smallest. Each person keeps the widths in this browser.
// layout.ts clamps each width to the limits of the window size.
import { session } from '../session.svelte';

export type Side = 'file' | 'listing' | 'air';

/** The width of each panel in pixels. 0: the smallest width. */
let file = $state(0);
let listing = $state(0);
let air = $state(0);
/** True while a person drags an edge. The map then follows the edge with no ease. */
let dragging = $state(false);
let loadedFor: number | null | undefined;

function key(): string {
	return `scout.widths.${session.user?.id ?? 0}`;
}

/** Read the widths of the person. The map page calls it on start and when the person changes. */
function load(): void {
	const id = session.user?.id ?? null;
	if (loadedFor === id) return;
	loadedFor = id;
	try {
		const v = JSON.parse(localStorage.getItem(key()) ?? 'null');
		file = Number(v?.file) || 0;
		listing = Number(v?.listing) || 0;
		air = Number(v?.air) || 0;
	} catch {
		// The panels start at their smallest widths.
	}
}

function save(): void {
	try {
		localStorage.setItem(key(), JSON.stringify({ file, listing, air }));
	} catch {
		// The widths apply to this page view only.
	}
}

export const widths = {
	load,
	get file(): number {
		return file;
	},
	get listing(): number {
		return listing;
	},
	get air(): number {
		return air;
	},
	get dragging(): boolean {
		return dragging;
	},
	set dragging(value: boolean) {
		dragging = value;
		if (!value) save();
	},
	set(side: Side, px: number): void {
		const v = Math.round(px);
		if (side === 'file') file = v;
		else if (side === 'listing') listing = v;
		else air = v;
		if (!dragging) save();
	}
};
