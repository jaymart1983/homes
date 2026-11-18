// Photo rules of the place card (Google Places photos, branch places-photos). No request in this file.
//
// - The server answers with a view: state "pending", "ready" or "none", and up to 5 photos.
//   Each photo has a state: "idle" (not asked for), "pending", "ready" or "none" (cap or error).
// - The card shows the gallery only while one photo is ready or pending. Else it shows nothing (no error).
// - The arrows move over the photos that are not "none". The list wraps at the two ends, as in the listing panel.
// - Each image comes from the app origin only (/api/places/<id>/photos/<i>/image). The CSP stays the E-7 policy.
// - Google requires the author names (with their links) and the text "Google Maps" on each photo.
import { stepIndex } from '../listing/photoRoll';
import { safeExternal } from './links';

export type PhotoState = 'idle' | 'pending' | 'ready' | 'none';

export interface PhotoAuthor {
	name: string;
	href: string | null;
}

export interface PlacePhoto {
	index: number;
	state: PhotoState;
	src: string | null;
	authors: PhotoAuthor[];
}

export interface PhotoView {
	state: 'pending' | 'ready' | 'none';
	photos: PlacePhoto[];
	attribution: string | null;
}

/** Poll the server each POLL_MS while a load waits. Stop after POLL_MAX polls. */
export const POLL_MS = 1000;
export const POLL_MAX = 25;

const STATES: PhotoState[] = ['idle', 'pending', 'ready', 'none'];
export const NO_PHOTOS: PhotoView = { state: 'none', photos: [], attribution: null };

function imagePath(placeId: number, index: number): string {
	return `/api/places/${placeId}/photos/${index}/image`;
}

/** Read the server view. Each bad value gives "no photo". A src must be the image path of this place. */
export function readView(raw: unknown, placeId: number): PhotoView {
	if (!raw || typeof raw !== 'object') return NO_PHOTOS;
	const r = raw as Record<string, unknown>;
	const state = r.state === 'pending' || r.state === 'ready' ? r.state : 'none';
	const photos: PlacePhoto[] = [];
	if (state === 'ready' && Array.isArray(r.photos)) {
		for (const p of r.photos.slice(0, 5)) {
			if (!p || typeof p !== 'object') continue;
			const q = p as Record<string, unknown>;
			const index = Number(q.index);
			if (!Number.isInteger(index) || index < 0 || index > 4) continue;
			const st = STATES.includes(q.state as PhotoState) ? (q.state as PhotoState) : 'none';
			const src = typeof q.src === 'string' && q.src.startsWith(imagePath(placeId, index) + '?') ? q.src : null;
			const authors = Array.isArray(q.authors)
				? q.authors
						.filter((a): a is Record<string, unknown> => !!a && typeof a === 'object' && typeof a.name === 'string' && !!a.name.trim())
						.slice(0, 3)
						.map((a) => ({ name: String(a.name).trim(), href: safeExternal(a.uri) }))
				: [];
			photos.push({ index, state: st === 'ready' && !src ? 'none' : st, src: st === 'ready' ? src : null, authors });
		}
	}
	const attribution = typeof r.attribution === 'string' && r.attribution.trim() ? r.attribution.trim() : null;
	return { state, photos, attribution };
}

/** The photos that the arrows can show: each photo that is not "none". */
export function shown(v: PhotoView): PlacePhoto[] {
	return v.photos.filter((p) => p.state !== 'none');
}

/** True when the card shows the gallery: the search waits, or one photo is ready or loads. */
export function hasGallery(v: PhotoView): boolean {
	if (v.state === 'pending') return true;
	return v.state === 'ready' && v.photos.some((p) => p.state === 'ready' || p.state === 'pending');
}

/** Return the photo at a position of the shown list. A position past the end gives the last photo. */
export function photoAt(v: PhotoView, pos: number): PlacePhoto | null {
	const list = shown(v);
	if (!list.length) return null;
	return list[Math.min(Math.max(0, pos), list.length - 1)];
}

/** Move the position by delta over the shown list. The list wraps. */
export function step(v: PhotoView, pos: number, delta: number): number {
	return stepIndex(pos, delta, shown(v).length);
}

/** True when the card must ask the server again: the search waits or the photo on screen loads. */
export function needsPoll(v: PhotoView, current: PlacePhoto | null): boolean {
	return v.state === 'pending' || current?.state === 'pending';
}
