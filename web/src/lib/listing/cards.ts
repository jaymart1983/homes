// Listing cards of the File view and AiF (round 4): a thumbnail, the price, the facts and the address.
// GET /api/listings/cards gives 30 or fewer cards. This module keeps a cache for the page view.
import { api } from '../api';
import { proxyImage } from './links';

export interface ListingCard {
	id: number;
	address: string | null;
	city: string | null;
	price: number | null;
	beds: number | null;
	baths: number | null;
	sqft: number | null;
	status: string | null;
	lat: number | null;
	lon: number | null;
	/** The signed cover photo on the photo proxy host, or null. */
	thumb: string | null;
}

const MAX_CARDS = 30;
const cache = new Map<number, ListingCard>();

/** Return the cards of the ids, in the same order. A listing that does not exist has no card. */
export async function loadCards(ids: number[]): Promise<ListingCard[]> {
	const want = [...new Set(ids)].slice(0, MAX_CARDS);
	const missing = want.filter((id) => !cache.has(id));
	if (missing.length) {
		const r = await api<{ cards: ListingCard[] }>(`/api/listings/cards?ids=${missing.join(',')}`);
		for (const c of r.cards) cache.set(c.id, { ...c, thumb: proxyImage(c.thumb) });
	}
	return want.map((id) => cache.get(id)).filter((c): c is ListingCard => !!c);
}

/** The short facts of a card, for example "3 bd · 2 ba · 1,800 sq ft". */
export function factsText(c: Pick<ListingCard, 'beds' | 'baths' | 'sqft'>): string {
	const n = new Intl.NumberFormat('en-US');
	return [
		c.beds !== null ? `${c.beds} bd` : '',
		c.baths !== null ? `${c.baths} ba` : '',
		c.sqft !== null ? `${n.format(c.sqft)} sq ft` : ''
	]
		.filter(Boolean)
		.join(' · ');
}
