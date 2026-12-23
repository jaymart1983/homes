// Zoom and pan of the photo lightbox (./PhotoOverlay.svelte, owner 2026-11-18).
// The view is translate(x, y) scale(s) with transform-origin 0 0, in px of the frame of size w x h.
// The functions have no page state, so that a unit test can run each function alone.

export interface Zoom {
	s: number;
	x: number;
	y: number;
}

export const NO_ZOOM: Zoom = { s: 1, x: 0, y: 0 };
export const MAX_ZOOM = 4;
/** A double tap or a double click zooms to this scale. */
export const TAP_ZOOM = 2;

/** Keep the zoomed photo over the whole frame: no empty band at an edge. Scale 1 has no pan. */
export function clampPan(z: Zoom, w: number, h: number): Zoom {
	if (z.s <= 1) return NO_ZOOM;
	const x = Math.min(0, Math.max(w - w * z.s, z.x));
	const y = Math.min(0, Math.max(h - h * z.s, z.y));
	return { s: z.s, x, y };
}

/** Zoom by `factor` around the frame point (px, py). The point under the finger stays in place. */
export function zoomAt(z: Zoom, factor: number, px: number, py: number, w: number, h: number): Zoom {
	const s = Math.min(MAX_ZOOM, Math.max(1, z.s * factor));
	const k = s / z.s;
	return clampPan({ s, x: px - (px - z.x) * k, y: py - (py - z.y) * k }, w, h);
}

/** Move the zoomed photo by (dx, dy) px. */
export function panBy(z: Zoom, dx: number, dy: number, w: number, h: number): Zoom {
	return clampPan({ s: z.s, x: z.x + dx, y: z.y + dy }, w, h);
}

/** A double tap: zoom to TAP_ZOOM at the point, or back to scale 1 when the photo is zoomed. */
export function toggleAt(z: Zoom, px: number, py: number, w: number, h: number): Zoom {
	return z.s > 1 ? NO_ZOOM : zoomAt(z, TAP_ZOOM / z.s, px, py, w, h);
}

/** The zoom factor of a trackpad pinch (a wheel event with ctrlKey) or a ctrl + wheel turn. */
export function wheelFactor(deltaY: number): number {
	return Math.exp(-deltaY * 0.01);
}
