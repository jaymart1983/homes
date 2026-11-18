// The floating layout of the map (owner, 2026-11-18). The map fills the window. The top bar, the tile stack,
// the File window, the listing panel and the AiR chat float over it.
// mapInsets() gives the map edges that the panels cover. The map keeps its center in the free part (MapView).
// No Svelte import. The unit tests load this module as plain TypeScript.
import type { Insets } from '../map/camera';
import { TILE_PEEK } from '../files/tileLook';

/** Below this width the phone layout applies: the tile strip, the File sheet and bottom sheets. */
export const DESK_MIN = 800;
/** The height of the top bar: one row on a desktop, two rows on a phone. */
export const BAR_DESK = 60;
export const BAR_PHONE = 108;
/** The gap between the tile stack and the File window. */
export const FILE_GAP = 12;
/** The width of the listing panel from 800 px (lib/listing/ListingPanel.svelte) and its gap. */
export const LISTING_W = 380;
/** The AiR chat panel (lib/air/AirBubble.svelte): its width and its left edge. */
export const AIR_W = 380;
export const AIR_LEFT = 10;
/** The phone parts: the File sheet (share of the height), the listing sheet (lib/listing), the tile strip. */
export const PHONE_FILE = 0.78;
export const PHONE_LISTING = 0.62;
export const PHONE_STRIP = 58;
/** The smallest free part of the map. */
const MIN_FREE = 120;

/** The width of the File window: about half the window, never over the tile peek. */
export function fileWidth(width: number): number {
	const max = width - TILE_PEEK - FILE_GAP - 16;
	return Math.round(Math.max(Math.min(width * 0.5, max), Math.min(360, max)));
}

/**
 * The width that the Files parts take at the right edge (CSS --files-w). Map panels keep clear of it.
 * pull: the extra width of half-pulled tiles (TILE_HALF while a selected listing is in a File).
 */
export function filesWidth(width: number, fileOpen: boolean, pull = 0): number {
	return (fileOpen ? TILE_PEEK + FILE_GAP + fileWidth(width) : TILE_PEEK) + pull;
}

export interface Shell {
	width: number;
	height: number;
	/** A File window shows (the panel mode, not the expanded mode). */
	fileOpen: boolean;
	listingOpen: boolean;
	airOpen: boolean;
	/** The extra width of half-pulled tiles at the right edge. The File window and the panels move left. */
	pull?: number;
}

/** Return the map edges that the floating panels cover. */
export function mapInsets(s: Shell): Insets {
	let out: Insets;
	if (s.width >= DESK_MIN) {
		const files = filesWidth(s.width, s.fileOpen, s.pull ?? 0);
		const right = s.listingOpen ? 8 + files + LISTING_W : files;
		out = { left: s.airOpen ? AIR_LEFT + AIR_W + 8 : 0, right, top: BAR_DESK, bottom: 0 };
	} else {
		let bottom = PHONE_STRIP;
		if (s.fileOpen) bottom = Math.round(s.height * PHONE_FILE);
		else if (s.listingOpen) bottom = Math.round(s.height * PHONE_LISTING) + 8;
		else if (s.airOpen) bottom = Math.round(Math.min(s.height * 0.7, s.height - 200)) + 84;
		out = { left: 0, right: 0, top: BAR_PHONE, bottom };
	}
	return fit(out, s.width, s.height);
}

/** Keep a free part of MIN_FREE pixels or more. The panel side gives way first. */
function fit(p: Insets, width: number, height: number): Insets {
	const out = { ...p };
	const overX = out.left + out.right - (width - MIN_FREE);
	if (overX > 0) {
		const fromLeft = Math.min(out.left, overX);
		out.left -= fromLeft;
		out.right = Math.max(0, out.right - (overX - fromLeft));
	}
	const overY = out.top + out.bottom - (height - MIN_FREE);
	if (overY > 0) {
		const fromBottom = Math.min(out.bottom, overY);
		out.bottom -= fromBottom;
		out.top = Math.max(0, out.top - (overY - fromBottom));
	}
	return out;
}
