// The Files of each listing (owner, 2026-11-18). The File list gives listing_ids for each File: its own listing,
// then the listing chips of its text. An older server gives listing_id only.
// The map draws a File tab on the pill of each listing in a File. A selected listing pulls its File tiles half out.
// No Svelte import. The unit tests load this module as plain TypeScript.
import { tileLook } from './tileLook';

/** The fields of a File tile that the lookup reads. */
export interface FileListings {
	id: number;
	listing_id: number | null;
	listing_ids?: number[];
}

/** Return the listings of one File: listing_ids, else the own listing. */
export function listingsOf(f: FileListings): number[] {
	if (Array.isArray(f.listing_ids)) return f.listing_ids;
	return f.listing_id ? [f.listing_id] : [];
}

/** Map each listing id to the ids of the Files that hold it, in the order of the File list. */
export function filesByListing(files: readonly FileListings[]): Map<number, number[]> {
	const out = new Map<number, number[]>();
	for (const f of files) {
		for (const lid of listingsOf(f)) {
			const ids = out.get(lid);
			if (!ids) out.set(lid, [f.id]);
			else if (!ids.includes(f.id)) ids.push(f.id);
		}
	}
	return out;
}

/** Map each listing id to the hues of its first Files (at most max), for the File tabs of the map pills. */
export function tabHues(byListing: ReadonlyMap<number, readonly number[]>, max = 2): Map<number, number[]> {
	const out = new Map<number, number[]>();
	for (const [lid, ids] of byListing) out.set(lid, ids.slice(0, max).map((id) => tileLook(id).hue));
	return out;
}
