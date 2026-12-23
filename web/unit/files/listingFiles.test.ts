// Unit tests of the listing to Files lookup (owner, 2026-11-18): File tabs on the map and half-pulled tiles.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { filesByListing, listingsOf, tabHues } from '../../src/lib/files/listingFiles.ts';
import { tileLook } from '../../src/lib/files/tileLook.ts';

const FILES = [
	{ id: 10, listing_id: 1, listing_ids: [1, 2, 3] },
	{ id: 11, listing_id: null, listing_ids: [3, 4] },
	{ id: 12, listing_id: 5 },
	{ id: 13, listing_id: null, listing_ids: [3] }
];

describe('the Files of each listing', () => {
	it('uses listing_ids, else the own listing of an older server', () => {
		assert.deepEqual(listingsOf(FILES[0]), [1, 2, 3]);
		assert.deepEqual(listingsOf(FILES[2]), [5]);
		assert.deepEqual(listingsOf({ id: 1, listing_id: null }), []);
	});

	it('maps a listing to each File that holds it, once each, in list order', () => {
		const by = filesByListing(FILES);
		assert.deepEqual(by.get(3), [10, 11, 13]);
		assert.deepEqual(by.get(1), [10]);
		assert.deepEqual(by.get(5), [12]);
		assert.equal(by.get(99), undefined);
		assert.deepEqual(filesByListing([{ id: 1, listing_id: 7, listing_ids: [7, 7] }]).get(7), [1]);
	});

	it('gives at most two tab hues for a listing, in the colors of the tiles', () => {
		const hues = tabHues(filesByListing(FILES));
		assert.deepEqual(hues.get(3), [tileLook(10).hue, tileLook(11).hue]);
		assert.deepEqual(hues.get(5), [tileLook(12).hue]);
	});
});
