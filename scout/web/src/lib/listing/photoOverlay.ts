// Layout and index rules of the full-screen photo overlay (./PhotoOverlay.svelte, owner 2026-11-18).
// The functions have no page state, so that a unit test can run each function alone.
import { keyStep, stepIndex } from './photoRoll';

/** One signed photo of GET /api/listings/<id>/photos. */
export interface ListingPhoto {
	seq: number;
	medium: string;
	large: string | null;
}

/** A window narrower than this width (px) stacks the overlay: photo, thumbnails, then the data. */
export const STACK_BELOW = 768;

/** A swipe changes the photo when the finger moves this many pixels sideways. */
export const SWIPE_PX = 40;

/**
 * The two overlay layouts.
 * - split: the photo at the top left (3/4 of the width and 3/4 of the height), the thumbnails under it,
 *   and the listing data in a full-height column at the right (1/4 of the width).
 * - stack: the photo on top, the thumbnails under it, then the listing data. The data column scrolls.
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

/**
 * Return the scrollLeft that shows one thumbnail in the strip, with `pad` px of room.
 * A thumbnail that shows fully keeps the current scrollLeft.
 */
export function stripScroll(itemLeft: number, itemWidth: number, scrollLeft: number, viewWidth: number, pad = 8): number {
	if (itemLeft - pad < scrollLeft) return Math.max(0, itemLeft - pad);
	if (itemLeft + itemWidth + pad > scrollLeft + viewWidth) return Math.max(0, itemLeft + itemWidth + pad - viewWidth);
	return scrollLeft;
}

/** True for a plain primary click. A click with a modifier key (a new tab or window) keeps the link action. */
export function isPlainClick(e: { button: number; ctrlKey: boolean; metaKey: boolean; shiftKey: boolean; altKey: boolean }): boolean {
	return e.button === 0 && !e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey;
}
