// Map camera helpers (stream S5): the start view, the ?c= link focus and the camera of this tab.
// The camera of this tab is in sessionStorage key "scout.camera". The map returns to it after a visit to another page.
// Browser storage can fail (private mode, blocked storage). Each read and write is in try/catch.

export const CAMERA_KEY = 'scout.camera';

/** Start view when no link, no stored camera and no saved area applies (the old "Utah" view). */
export const DEFAULT_VIEW: { center: [number, number]; zoom: number } = { center: [-111.89, 40.62], zoom: 9.3 };

export interface StoredCamera {
	center: [number, number];
	zoom: number;
}

function validCamera(v: unknown): StoredCamera | null {
	if (!v || typeof v !== 'object') return null;
	const c = (v as { center?: unknown }).center;
	const z = (v as { zoom?: unknown }).zoom;
	if (!Array.isArray(c) || c.length !== 2) return null;
	const [lon, lat] = c.map(Number);
	const zoom = Number(z);
	if (![lon, lat, zoom].every(Number.isFinite)) return null;
	if (lon < -180 || lon > 180 || lat < -90 || lat > 90 || zoom < 0 || zoom > 22) return null;
	return { center: [lon, lat], zoom };
}

export function readSessionCamera(store: Pick<Storage, 'getItem'> | null = safeSession()): StoredCamera | null {
	try {
		return validCamera(JSON.parse(store?.getItem(CAMERA_KEY) ?? 'null'));
	} catch {
		return null;
	}
}

export function writeSessionCamera(cam: StoredCamera, store: Pick<Storage, 'setItem'> | null = safeSession()): void {
	try {
		store?.setItem(CAMERA_KEY, JSON.stringify({ center: cam.center.map((v) => Math.round(v * 1e6) / 1e6), zoom: Math.round(cam.zoom * 100) / 100 }));
	} catch {
		// The camera applies to this page view only.
	}
}

function safeSession(): Storage | null {
	try {
		return typeof sessionStorage === 'undefined' ? null : sessionStorage;
	} catch {
		return null;
	}
}

/** Parse the link form ?c=<lat>,<lon>,<zoom> (section 7.5 of the plan). Returns null for a bad value. */
export function parseFocus(url: { searchParams: { get(name: string): string | null } }): StoredCamera | null {
	const c = url.searchParams.get('c');
	if (!c) return null;
	const parts = c.split(',').map(Number);
	if (parts.length !== 3) return null;
	const [lat, lon, zoom] = parts;
	return validCamera({ center: [lon, lat], zoom });
}

/** The edges of the map that panels cover, in pixels. */
export interface Insets {
	left: number;
	right: number;
	top: number;
	bottom: number;
}

/**
 * Round 4: the move that shows a marker in the free part of the map (the map minus the panels).
 * Return null when the marker is inside the free part with the margin: the map stays.
 * Else return the pixel shift [dx, dy] of the map center that puts the marker in the middle of the free part.
 */
export function revealShift(marker: [number, number], size: [number, number], pad: Insets, margin = 24): [number, number] | null {
	const [x, y] = marker;
	const [w, h] = size;
	const left = pad.left;
	const right = Math.max(left + 1, w - pad.right);
	const top = pad.top;
	const bottom = Math.max(top + 1, h - pad.bottom);
	const inside = x >= left + margin && x <= right - margin && y >= top + margin && y <= bottom - margin;
	if (inside) return null;
	return [x - (left + right) / 2, y - (top + bottom) / 2];
}
