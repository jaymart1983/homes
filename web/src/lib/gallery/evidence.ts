// Evidence photos of an AI finding (work package AG-9, subsystem-ai-agents.md section 8.2).
//
// Rules:
// - The gallery finds a photo by its photo_key, not by its position. A reorder does not break the link.
// - A photo that the source removed (gone_at is set) or that Scout does not know shows "photo removed".
// - Each image comes from the signed proxy host only (lib/listing/links.ts, proxyImage).
import { api } from '../api';
import { proxyImage } from '../listing/links';

export interface KeyState {
	seq: number | null;
	status: 'ok' | 'removed';
}

export interface ProxyPhoto {
	seq: number;
	medium: string;
	large: string | null;
}

export interface EvidenceData {
	keys: Record<string, KeyState>;
	photos: ProxyPhoto[];
	/** Text that says why the listing has no photo, or an empty text. */
	note: string;
}

export type Located = { status: 'ok'; photo: ProxyPhoto } | { status: 'removed' } | { status: 'unavailable' };

/**
 * Find the photo of one photo_key.
 * - removed: the key is gone or not known.
 * - unavailable: the key exists, but the app has no signed URL for it (photo filter or proxy not set up).
 */
export function locate(photoKey: string, keys: Record<string, KeyState>, photos: ProxyPhoto[]): Located {
	const state = Object.hasOwn(keys, photoKey) ? keys[photoKey] : undefined;
	if (!state || state.status !== 'ok' || state.seq === null) return { status: 'removed' };
	const photo = photos.find((p) => p.seq === state.seq && proxyImage(p.medium));
	return photo ? { status: 'ok', photo } : { status: 'unavailable' };
}

interface PhotoAnswer {
	filter: { passes: boolean; message: string | null };
	proxy_ready: boolean;
	photos: ProxyPhoto[];
}

/** Load the photo keys and the signed photo URLs of one listing. */
export async function loadEvidence(listingId: number, signal?: AbortSignal): Promise<EvidenceData> {
	const [k, p] = await Promise.all([
		api<{ keys: Record<string, KeyState> }>(`/api/listings/${listingId}/photo-keys`, { signal }),
		api<PhotoAnswer>(`/api/listings/${listingId}/photos`, { signal })
	]);
	let note = '';
	if (!p.filter.passes) note = p.filter.message ?? 'Photos outside your filter';
	else if (!p.proxy_ready) note = 'The photo proxy is not set up yet.';
	return { keys: k.keys ?? {}, photos: (p.photos ?? []).filter((x) => proxyImage(x.medium)), note };
}
