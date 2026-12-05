// The listings of a File tile (owner, 2026-11-18): the addresses on the tile face, with the cover photo for the
// hover card. The tile list has no listing refs. A tile loads them on its first hover from GET /api/files/<id>/live
// (no "seen" mark), then the cards from GET /api/listings/cards. The cache key holds the File version.
import { loadCards, type ListingCard } from '../listing/cards';
import { getFileLive, type FileTile } from './api';

/** The most addresses that a tile face shows. */
export const TILE_ADDRESSES = 3;

const cache = new Map<string, Promise<ListingCard[]>>();

function idsOf(tile: FileTile, refs: { type: string; id: number }[] | null): number[] {
	const ids = tile.listing_id ? [tile.listing_id] : [];
	for (const r of refs ?? []) if (r.type === 'listing' && !ids.includes(r.id)) ids.push(r.id);
	return ids;
}

/** Return the listing cards of a File, at most 30. A failure gives an empty list. */
export function tileListings(tile: FileTile): Promise<ListingCard[]> {
	const key = `${tile.id}:${tile.version}`;
	let p = cache.get(key);
	if (!p) {
		p = getFileLive(tile.id, 0)
			.then((live) => idsOf(tile, live.refs))
			.catch(() => idsOf(tile, null))
			.then((ids) => (ids.length ? loadCards(ids) : []))
			.catch(() => []);
		cache.set(key, p);
	}
	return p;
}
