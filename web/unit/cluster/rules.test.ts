// Unit tests of the required groups of a cluster rule (CLU-02). The tests send no request.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { addReq, normalizeParams, sameParams, pruneGroups, removeReq, reqOn, ruleGroups, toggleGroup, toggleReq, YOUR_RULE, type CategoryGroup } from '../../src/lib/cluster/rules.ts';

const GROUPS: CategoryGroup[] = [
	{ key: 'restaurant', label: 'Restaurant', categories: ['restaurant'] },
	{ key: 'coffee', label: 'Coffee shop', categories: ['coffee'] },
	{ key: 'wine', label: 'Wine bar', categories: ['wine_bar', 'winery'] },
	{ key: 'brewery', label: 'Brewery', categories: ['brewery'] },
	{ key: 'fast_food', label: 'Fast food', categories: ['fast_food'] },
	{ key: 'bar', label: 'Bar', categories: ['bar'] }
];
const DRINKS = {
	...YOUR_RULE,
	categories: ['coffee', 'bar', 'brewery', 'wine_bar'],
	min_count: 2,
	res_mode: 'off' as const,
	require_groups: [['coffee'], ['bar', 'brewery', 'wine_bar']]
};

describe('required groups', () => {
	it('keeps bar and the groups from browser storage', () => {
		const p = normalizeParams(DRINKS);
		assert.deepEqual(p.categories, ['coffee', 'wine_bar', 'brewery', 'bar']);
		assert.deepEqual(p.require_groups, [['coffee'], ['wine_bar', 'brewery', 'bar']]);
		assert.deepEqual(normalizeParams({}).require_groups, []);
		assert.deepEqual(normalizeParams({ categories: ['coffee'], require_groups: [['bar'], 'x', ['coffee']] }).require_groups, [['coffee']]);
	});

	it('removes a category from each group when the category goes off', () => {
		const coffee = GROUPS[1];
		const off = toggleGroup(DRINKS, coffee);
		assert.deepEqual(off.require_groups, [['bar', 'brewery', 'wine_bar']]);
		assert.deepEqual(pruneGroups([['a'], ['b', 'c']], ['c']), [['c']]);
	});

	it('adds, toggles and removes a row', () => {
		assert.deepEqual(
			ruleGroups(DRINKS, GROUPS).map((g) => g.key),
			['coffee', 'wine', 'brewery', 'bar']
		);
		const added = addReq(DRINKS, GROUPS);
		assert.deepEqual(added.require_groups[2], ['coffee']);
		// The wine check box adds only the wine category of the rule (no winery).
		const wine = toggleReq(added, 2, GROUPS[2]);
		assert.deepEqual(wine.require_groups[2], ['coffee', 'wine_bar']);
		assert.ok(reqOn(wine.require_groups[2], GROUPS[2]));
		// The last category of a row stays on.
		assert.equal(toggleReq(DRINKS, 0, GROUPS[1]), DRINKS);
		assert.deepEqual(removeReq(wine, 2).require_groups, DRINKS.require_groups);
	});
});

describe('sameParams', () => {
	it('ignores the key order and the category order', () => {
		const a = normalizeParams({ ...YOUR_RULE, require_groups: [['coffee'], ['wine_bar', 'brewery']] });
		const b = { region: a.region, require_groups: [['coffee'], ['brewery', 'wine_bar']], ...a, categories: [...a.categories].reverse() };
		assert.equal(sameParams(a, b), true);
		assert.equal(sameParams(a, { ...a, require_groups: [] }), false);
	});
});
