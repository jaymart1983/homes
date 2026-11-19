// Position of the small listing preview card next to the pointer (./PeekCard.svelte, owner 2026-11-18).
// The File tile addresses and the map listing pins use the same card. The function has no page state.

/** The width of the card in px. */
export const PEEK_W = 210;
/** The room between the pointer and the card in px. */
export const PEEK_GAP = 14;
/** The minimum room between the card and the window edge in px. */
const EDGE = 8;

/**
 * Return the window position of the card. x is the pointer, mid is the vertical middle of the target (window px).
 * The card shows right of the pointer, or left of it at the right edge of the window. It stays inside the window.
 */
export function peekPosition(x: number, mid: number, cardH: number, winW: number, winH: number, cardW = PEEK_W): { left: number; top: number } {
	const left = x + PEEK_GAP + cardW <= winW - EDGE ? x + PEEK_GAP : Math.max(EDGE, x - PEEK_GAP - cardW);
	const top = Math.round(Math.min(winH - cardH - EDGE, Math.max(EDGE, mid - cardH / 2)));
	return { left, top };
}

/** A rectangle in window px. */
export interface Rect {
	left: number;
	top: number;
	right: number;
	bottom: number;
}

/** The room between the hovered tile and the photo preview, in px. */
export const PREVIEW_GAP = 16;

/**
 * The place of the large photo preview of the panel grid (./Gallery.svelte, owner 2026-11-18). The preview has the
 * width of the photo area and the ratio of the photo (previewRatio), so the photo fills it with no crop.
 * It shows above the hovered tile with a gap, so it never covers the tile.
 * With no room above, it shows below the tile. It stays inside the window.
 */
export function previewPlace(tile: Rect, area: Rect, winW: number, winH: number, gap = PREVIEW_GAP, ratio = 1.6): { left: number; top: number; width: number; height: number; below: boolean } {
	const width = Math.min(area.right - area.left, winW - 2 * EDGE);
	const height = Math.round(width / ratio);
	const left = Math.round(Math.min(winW - EDGE - width, Math.max(EDGE, area.left)));
	const above = tile.top - gap - height;
	if (above >= EDGE) return { left, top: Math.round(above), width, height, below: false };
	const below = Math.min(winH - EDGE - height, tile.bottom + gap);
	return { left, top: Math.round(below), width, height, below: true };
}

/** The preview ratio range: 4:3 to 16:9. A missing or bad ratio gives 16:10. */
export const PREVIEW_RATIO_MIN = 4 / 3;
export const PREVIEW_RATIO_MAX = 16 / 9;

/** Return the width-to-height ratio of the preview box for a photo of naturalWidth x naturalHeight. */
export function previewRatio(width: number, height: number): number {
	if (!(width > 0) || !(height > 0)) return 1.6;
	return Math.min(PREVIEW_RATIO_MAX, Math.max(PREVIEW_RATIO_MIN, width / height));
}
