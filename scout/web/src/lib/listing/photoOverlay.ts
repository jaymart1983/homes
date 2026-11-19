// Layout and index rules of the full-screen photo overlay (./PhotoOverlay.svelte, owner 2026-11-18).
// The functions have no page state, so that a unit test can run each function alone.
import { keyStep, stepIndex } from './photoRoll';

/** One signed photo of GET /api/listings/<id>/photos. */
export interface ListingPhoto {
	seq: number;
	medium: string;
	large: string | null;
}

/** A window narrower than this width (px) stacks the overlay: the photo grid, then the data. */
export const STACK_BELOW = 768;

/** A swipe changes the photo when the finger moves this many pixels sideways. */
export const SWIPE_PX = 40;

/**
 * The two overlay layouts.
 * - split: the photo grid in the left 3/4 of the width, the listing data in a full-height column at the right.
 * - stack: the photo grid (2 tiles in each row), then the listing data. The overlay scrolls.
 */
export type OverlayLayout = 'split' | 'stack';

/** Return the layout for a window width in px. */
export function overlayLayout(width: number): OverlayLayout {
	return width < STACK_BELOW ? 'stack' : 'split';
}

/** Return the new index for a key, or null when the key does not move the overlay. Home and End go to the ends. */
export function overlayKey(key: string, index: number, total: number): number | null {
	if (total <= 0) return null;
	if (key === 'Home') return 0;
	if (key === 'End') return total - 1;
	const d = keyStep(key);
	return d ? stepIndex(index, d, total) : null;
}

/** Return the photos to load before the person asks for them: the next photo, then the previous photo. */
export function preloadOrder(index: number, total: number): number[] {
	if (total <= 1) return [];
	const next = stepIndex(index, 1, total);
	const prev = stepIndex(index, -1, total);
	return next === prev ? [next] : [next, prev];
}

/** Return the step of a swipe: 1 (next) for a swipe to the left, -1 for a swipe to the right, else 0. */
export function swipeStep(dx: number, dy: number, min = SWIPE_PX): number {
	if (Math.abs(dx) < min || Math.abs(dx) <= Math.abs(dy)) return 0;
	return dx < 0 ? 1 : -1;
}

/** True for a plain primary click. A click with a modifier key (a new tab or window) keeps the link action. */
export function isPlainClick(e: { button: number; ctrlKey: boolean; metaKey: boolean; shiftKey: boolean; altKey: boolean }): boolean {
	return e.button === 0 && !e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey;
}

/** The number of grid columns: 2 on a phone, about 4 on a desktop (one column for each 240 px), 3 to 6. */
export function gridColumns(width: number, layout: OverlayLayout): number {
	if (layout === 'stack') return 2;
	return Math.min(6, Math.max(3, Math.round((width * 0.75) / 240)));
}

/**
 * Return the tile for a key on the grid, or null when the key does not move the focus.
 * ArrowLeft and ArrowRight move one tile. ArrowUp and ArrowDown move one row. The focus stops at the ends.
 */
export function gridMove(key: string, index: number, total: number, cols: number): number | null {
	if (total <= 0) return null;
	const last = total - 1;
	switch (key) {
		case 'ArrowRight':
			return Math.min(last, index + 1);
		case 'ArrowLeft':
			return Math.max(0, index - 1);
		case 'ArrowDown':
			return index + cols <= last ? index + cols : index;
		case 'ArrowUp':
			return index - cols >= 0 ? index - cols : index;
		case 'Home':
			return 0;
		case 'End':
			return last;
		default:
			return null;
	}
}

export interface Box {
	left: number;
	top: number;
	right: number;
	bottom: number;
}

/**
 * The transform-origin of a hovered tile that grows by `scale`. A tile grows from its center. Near an edge of the
 * visible grid it grows away from that edge, so that the large tile stays in view.
 */
export function zoomOrigin(tile: Box, view: Box, scale = 2): string {
	const grow = (scale - 1) / 2;
	const w = (tile.right - tile.left) * grow;
	const h = (tile.bottom - tile.top) * grow;
	const x = tile.left - w < view.left ? 'left' : tile.right + w > view.right ? 'right' : 'center';
	const y = tile.top - h < view.top ? 'top' : tile.bottom + h > view.bottom ? 'bottom' : 'center';
	return `${x} ${y}`;
}

/** The photo grid of the listing panel (./Gallery.svelte): 4 tiles in each row, 3 on a phone (below 800 px). */
export function paneColumns(winW: number): number {
	return winW < 800 ? 3 : 4;
}

/** The tiles of the panel grid have this ratio of width to height. */
export const PANE_TILE_RATIO = 3 / 2;

/**
 * The maximum height of the panel photo grid in px: `rows` rows of tiles with the gaps between them.
 * Half a row shows at the bottom, so the person sees that the grid scrolls.
 */
export function paneGridHeight(width: number, cols: number, gap: number, rows = 2.5): number {
	const tile = (width - gap * (cols - 1)) / cols / PANE_TILE_RATIO;
	return Math.round(tile * rows + gap * Math.floor(rows));
}
