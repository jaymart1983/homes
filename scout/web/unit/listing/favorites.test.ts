// Unit tests of the favorites of AiR and AiF (round 4) and the "Favorited by" filter. The tests send no request.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { aiOnlyFavorites, favoriteNames, favoritedBy, type FavoriteRow } from '../../src/lib/listing/favorites.ts';
import { applyFilters, changedCount, normalizeFilters, serverFilters } from '../../src/lib/listing/filters.ts';
import { parsePillId, pillId, prepareListings } from '../../src/lib/map/layers/listings.ts';

const ME = 1;
const rows: FavoriteRow[] = [
	{ entity_id: 10, user_id: ME, user_name: 'Jason', actor: 'user', is_favorite: true },
	{ entity_id: 11, user_id: 2, user_name: 'Anna', is_favorite: true },
	{ entity_id: 12, user_id: null, user_name: 'AiF', actor: 'aif', is_favorite: true },
	{ entity_id: 10, user_id: null, user_name: 'AiR', actor: 'air', is_favorite: true },
	{ entity_id: 13, user_id: null, user_name: 'AiR', actor: 'air', is_favorite: false }
];

function point(id: number) {
	return { type: 'Feature' as const, id, geometry: { type: 'Point', coordinates: [-111.9 + id / 1000, 40.5] }, properties: { id, status: 'active', in_band: true, list_price: 500000 } };
}

describe('favorites of the persons, AiR and AiF', () => {
	it('knows who favorited each listing', () => {
		const by = favoritedBy(rows, ME);
		assert.deepEqual([...by.get(10)!].sort(), ['air', 'me']);
		assert.deepEqual([...by.get(11)!], ['other']);
		assert.deepEqual([...by.get(12)!], ['aif']);
		assert.equal(by.has(13), false);
		assert.deepEqual([...aiOnlyFavorites(rows)], [12]);
		assert.deepEqual(favoriteNames(rows, 10), ['Jason', 'AiR']);
	});

	it('filters by who favorited, default any, and keeps it out of a saved search', () => {
		const fc = { type: 'FeatureCollection' as const, features: [10, 11, 12, 14].map(point) };
		const ctx = { areaIds: null, dismissed: new Set<number>(), today: '2026-11-17', favoritedBy: favoritedBy(rows, ME) };
		const ids = (f: ReturnType<typeof normalizeFilters>) => applyFilters(fc, f, ctx).features.map((x) => x.id);
		assert.deepEqual(ids(normalizeFilters({})), [10, 11, 12, 14]);
		assert.deepEqual(ids(normalizeFilters({ favorited_by: ['aif'] })), [12]);
		assert.deepEqual(ids(normalizeFilters({ favorited_by: ['me', 'other', 'bad'] })), [10, 11]);
		assert.equal(changedCount(normalizeFilters({ favorited_by: ['air'] })), 1);
		assert.equal('favorited_by' in serverFilters(normalizeFilters({ favorited_by: ['air'] })), false);
	});

	it('gives an AI-only favorite a sparkle heart on the map', () => {
		const fc = { type: 'FeatureCollection' as const, features: [10, 12].map(point) };
		const out = prepareListings(fc, new Set([10, 12]), new Set(), new Date('2026-11-17'), new Set([12]));
		const byId = new Map(out.features.map((f) => [f.id, f.properties!]));
		assert.equal(byId.get(12)!.fav_ai, true);
		assert.equal(byId.get(10)!.fav_ai, false);
		assert.equal(parsePillId(String(byId.get(12)!.pill))!.ai, true);
		assert.equal(parsePillId(pillId('r', false, true, '500K'))!.ai, false);
		assert.equal(String(byId.get(12)!.dot_icon).startsWith('ld|a|'), true);
	});
});
