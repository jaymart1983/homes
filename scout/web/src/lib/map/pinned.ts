// Pinned listings (owner, 2026-11-18): the selected listing and the listings of the open File always show on the map.
// - A listing that the filters, the status filter or the Saved Area hide draws in the layer "listings-pinned".
//   Its pill has the selected look with a dashed edge: the "filtered out" look.
// - A pinned listing that the map already shows needs no second pill.
// - The data comes from the loaded listings, else from the listing cards (lib/listing/cards.ts).
import type { ListingCard } from '../listing/cards';
import { priceLabel, type Feature, type FeatureCollection } from './layers/listings';

/** The ids to pin: the selected listing first, then the listings of the open File. No duplicates. */
export function pinIds(selected: number | null, fileListings: readonly number[] = []): number[] {
	const ids = [selected, ...fileListings].filter((id): id is number => typeof id === 'number' && Number.isInteger(id) && id > 0);
	return [...new Set(ids)];
}

/**
 * The features of the pinned layer: each pinned id that the map does not show.
 * shownIds: the listings on the map. raw: each loaded listing. cards: the cards of the others.
 */
export function pinnedFeatures(
	ids: readonly number[],
	selected: number | null,
	shownIds: ReadonlySet<number>,
	raw: readonly Feature[],
	cards: readonly ListingCard[]
): FeatureCollection {
	const features: Feature[] = [];
	for (const id of ids) {
		if (shownIds.has(id)) continue;
		const f = raw.find((x) => Number(x.id ?? x.properties?.id) === id);
		const c = cards.find((x) => x.id === id);
		let geometry = f?.geometry ?? null;
		if (!geometry && c && c.lat !== null && c.lon !== null) geometry = { type: 'Point', coordinates: [c.lon, c.lat] };
		if (!geometry) continue;
		const props: Record<string, unknown> = f?.properties
			? { ...f.properties }
			: { list_price: c?.price ?? null, address_line: c?.address ?? '', city: c?.city ?? '', beds: c?.beds ?? null, baths: c?.baths ?? null, sqft: c?.sqft ?? null, status: c?.status ?? null };
		features.push({
			type: 'Feature',
			id,
			geometry,
			properties: { ...props, id, stack_n: 1, price_label: priceLabel(props.list_price) || '•', pin_selected: id === selected }
		});
	}
	return { type: 'FeatureCollection', features };
}

/** The ids that need a card: pinned, not shown and not loaded. */
export function cardIds(ids: readonly number[], shownIds: ReadonlySet<number>, raw: readonly Feature[]): number[] {
	const loaded = new Set(raw.map((x) => Number(x.id ?? x.properties?.id)));
	return ids.filter((id) => !shownIds.has(id) && !loaded.has(id));
}
