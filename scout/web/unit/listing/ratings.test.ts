// Unit tests of the listing ratings (2026-11-18): emojis, who rated, the map pill marks and the rating filter.
// The tests send no request.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { applyFilters, changedCount, normalizeFilters, serverFilters } from '../../src/lib/listing/filters.ts';
import {
	aiOnlyUp,
	downByPerson,
	emojiOf,
	otherRatings,
	pillRatings,
	ratedBy,
	ratingBadge,
	ratingLabel,
	ratingValue,
	type RatingRow
} from '../../src/lib/listing/ratings.ts';
import { parsePillId, prepareListings } from '../../src/lib/map/layers/listings.ts';

const ME = 1;
const rows: RatingRow[] = [
	{ entity_id: 10, user_id: ME, user_name: 'Jason', actor: 'user', rating: 4 },
	{ entity_id: 10, user_id: 2, user_name: 'Anna', rating: 1 },
	{ entity_id: 10, user_id: null, user_name: 'AiR', actor: 'air', rating: 5 },
	{ entity_id: 11, user_id: 2, user_name: 'Anna', rating: -5 },
	{ entity_id: 12, user_id: null, user_name: 'AiF', actor: 'aif', rating: 3 },
	{ entity_id: 13, user_id: null, user_name: 'AiR', actor: 'air', rating: null },
	{ entity_id: 15, user_id: null, user_name: 'AiR', actor: 'air', rating: -2 }
];

function point(id: number) {
	return { type: 'Feature' as const, id, geometry: { type: 'Point', coordinates: [-111.9 + id / 1000, 40.5] }, properties: { id, status: 'active', in_band: true, list_price: 500000 } };
}

describe('rating scale', () => {
	it('gives the emoji of each level, mild to strong', () => {
		assert.deepEqual([1, 2, 3, 4, 5].map(emojiOf), ['🙂', '😊', '😄', '😍', '🤩']);
		assert.deepEqual([-1, -2, -3, -4, -5].map(emojiOf), ['😐', '😕', '🙁', '😣', '🤢']);
		assert.equal(emojiOf(0), '');
		assert.equal(emojiOf(null), '');
		assert.equal(emojiOf(6), '');
		assert.equal(ratingValue('down', 4), -4);
		assert.equal(ratingValue('up', 9), 5);
		assert.equal(ratingLabel(4), 'Love it 😍');
		assert.equal(ratingLabel(null), 'No rating');
	});
});

describe('ratings of the persons, AiR and AiF', () => {
	it('knows who rated each listing and how', () => {
		const by = ratedBy(rows, ME);
		assert.deepEqual([...by.get(10)!], [['me', 4], ['other', 1], ['air', 5]]);
		assert.deepEqual([...by.get(11)!], [['other', -5]]);
		assert.equal(by.has(13), false);
		assert.deepEqual([...downByPerson(rows)], [11]);
		assert.deepEqual([...aiOnlyUp(rows)], [12]);
		assert.deepEqual(
			otherRatings(rows, 10, ME).map((o) => `${o.name} ${emojiOf(o.rating)}`),
			['Anna 🙂', 'AiR 🤩']
		);
	});

	it('shows at most 2 emojis on a pill, the persons first, and the AI only with no person', () => {
		const pills = pillRatings(rows, ME);
		assert.deepEqual(pills.get(10), { emojis: ['😍', '🙂'], up: true, ai: false });
		assert.deepEqual(pills.get(11), { emojis: ['🤢'], up: false, ai: false });
		assert.deepEqual(pills.get(12), { emojis: ['😄'], up: true, ai: true });
		assert.deepEqual(pills.get(15), { emojis: ['😕'], up: false, ai: true });
		assert.equal(pills.has(13), false);
	});

	it('draws the rating emojis on the map pill and puts up ratings on top', () => {
		const fc = { type: 'FeatureCollection' as const, features: [10, 11, 12, 14].map(point) };
		const out = prepareListings(fc, pillRatings(rows, ME), new Set(), new Date('2026-11-18'));
		const byId = new Map(out.features.map((f) => [f.id, f.properties!]));
		assert.equal(byId.get(10)!.rating_emojis, '😍🙂');
		assert.deepEqual(parsePillId(String(byId.get(10)!.pill))!.emojis, ['😍', '🙂']);
		assert.equal(byId.get(10)!.fav, true);
		assert.equal(byId.get(11)!.fav, false);
		assert.deepEqual(parsePillId(String(byId.get(11)!.pill))!.emojis, ['🤢']);
		assert.equal(parsePillId(String(byId.get(12)!.pill))!.ai, true);
		assert.equal(byId.get(12)!.fav_ai, true);
		assert.equal(String(byId.get(12)!.dot_icon).startsWith('ld|a|'), true);
		assert.equal(byId.get(14)!.rating_emojis, '');
		assert.ok(Number(byId.get(10)!.rank) > Number(byId.get(14)!.rank));
	});
});

describe('rating filter', () => {
	const fc = { type: 'FeatureCollection' as const, features: [10, 11, 12, 14, 15].map(point) };
	const ctx = { areaIds: null, dismissed: downByPerson(rows), today: '2026-11-18', favoritedBy: ratedBy(rows, ME) };
	const ids = (f: ReturnType<typeof normalizeFilters>) => applyFilters(fc, f, ctx).features.map((x) => x.id);

	it('hides a listing that a person rated down by default', () => {
		assert.deepEqual(ids(normalizeFilters({})), [10, 12, 14, 15]);
		assert.deepEqual(ids(normalizeFilters({ include_dismissed: true })), [10, 11, 12, 14, 15]);
	});

	it('filters by rater and direction, and shows down ratings when asked', () => {
		assert.deepEqual(ids(normalizeFilters({ rated_by: ['aif'] })), [12]);
		assert.deepEqual(ids(normalizeFilters({ rated_by: ['me', 'other', 'bad'] })), [10, 11]);
		assert.deepEqual(ids(normalizeFilters({ rated_by: ['other'], rating: 'up' })), [10]);
		assert.deepEqual(ids(normalizeFilters({ rated_by: ['other'], rating: 'down' })), [11]);
		assert.deepEqual(ids(normalizeFilters({ rating: 'up' })), [10, 12]);
		assert.deepEqual(ids(normalizeFilters({ rating: 'down' })), [11, 15]);
	});

	it('reads an old "Favorited by" filter as up ratings, counts the filter, and keeps it out of a saved search', () => {
		const old = normalizeFilters({ favorited_by: ['air', 'me'] });
		assert.deepEqual(old.rated_by, ['me', 'air']);
		assert.equal(old.rating, 'up');
		assert.equal(normalizeFilters({ rating: 'sideways' }).rating, 'any');
		assert.equal(changedCount(normalizeFilters({ rated_by: ['air'] })), 1);
		assert.equal(changedCount(normalizeFilters({ rating: 'down' })), 1);
		const server = serverFilters(normalizeFilters({ rated_by: ['air'], rating: 'up' }));
		assert.equal('rated_by' in server || 'rating' in server, false);
	});
});

describe('ratingBadge', () => {
	const rows: RatingRow[] = [
		{ entity_id: 9, user_id: 2, user_name: 'Anna', actor: 'user', rating: 4 },
		{ entity_id: 9, user_id: 1, user_name: 'Jay', actor: 'user', rating: 5 },
		{ entity_id: 9, user_id: null, user_name: 'AiF', actor: 'aif', rating: 2 },
		{ entity_id: 10, user_id: null, user_name: 'AiR', actor: 'air', rating: -2 }
	];
	it('shows the persons first, at most 2, and names each rater in the tooltip', () => {
		const b = ratingBadge(rows, 9, 1)!;
		assert.deepEqual(b.emojis, [emojiOf(5), emojiOf(4)]);
		assert.equal(b.ai, false);
		assert.equal(b.title, `Jay: ${emojiOf(5)} must see · Anna: ${emojiOf(4)} love it · AiF: ${emojiOf(2)} like`);
	});
	it('marks an AI-only rating, and gives null with no rating', () => {
		const b = ratingBadge(rows, 10, 1)!;
		assert.deepEqual(b.emojis, [emojiOf(-2)]);
		assert.equal(b.ai, true);
		assert.equal(ratingBadge(rows, 11, 1), null);
	});
});
