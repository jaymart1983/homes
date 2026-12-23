// Unit tests of the place card photo rules (Google Places photos). The tests send no request.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { hasGallery, needsPoll, photoAt, readView, shown, step } from '../../src/lib/place/photos.ts';

const ID = 501;

function photo(index: number, state: string, extra: Record<string, unknown> = {}) {
	return {
		index,
		state,
		src: state === 'ready' ? `/api/places/${ID}/photos/${index}/image?v=7` : null,
		authors: [{ name: `Ann ${index}`, uri: 'https://maps.google.com/maps/contrib/9' }],
		...extra
	};
}

function view(...photos: Record<string, unknown>[]) {
	return readView({ state: 'ready', photos, attribution: 'Google Maps' }, ID);
}

describe('readView', () => {
	it('reads a ready view', () => {
		const v = view(photo(0, 'ready'), photo(1, 'idle'));
		assert.equal(v.state, 'ready');
		assert.equal(v.attribution, 'Google Maps');
		assert.deepEqual(v.photos[0], {
			index: 0,
			state: 'ready',
			src: '/api/places/501/photos/0/image?v=7',
			authors: [{ name: 'Ann 0', href: 'https://maps.google.com/maps/contrib/9' }]
		});
		assert.equal(v.photos[1].src, null);
	});

	it('gives no photo for a bad answer', () => {
		for (const raw of [null, undefined, 'x', 3, [], { state: 'odd' }, { state: 'none', photos: [photo(0, 'ready')] }]) {
			const v = readView(raw, ID);
			assert.equal(v.state, 'none');
			assert.deepEqual(v.photos, []);
			assert.equal(hasGallery(v), false);
		}
	});

	it('refuses an image that is not on the image path of this place', () => {
		const v = view(
			photo(0, 'ready', { src: 'https://lh3.googleusercontent.com/places/x' }),
			photo(1, 'ready', { src: '/api/places/999/photos/1/image?v=7' }),
			photo(2, 'ready')
		);
		assert.deepEqual(
			v.photos.map((p) => p.state),
			['none', 'none', 'ready']
		);
		assert.deepEqual(shown(v).map((p) => p.index), [2]);
	});

	it('drops an author link that is not https or http', () => {
		const v = view(photo(0, 'ready', { authors: [{ name: 'Bo', uri: 'javascript:alert(1)' }, { name: '' }, 'x'] }));
		assert.deepEqual(v.photos[0].authors, [{ name: 'Bo', href: null }]);
	});

	it('keeps at most 5 photos with an index from 0 to 4', () => {
		const v = view(...[0, 1, 2, 3, 4, 5, 6].map((i) => photo(i, 'idle')));
		assert.equal(v.photos.length, 5);
		assert.equal(view(photo(7, 'idle')).photos.length, 0);
	});
});

describe('gallery', () => {
	it('shows while the search waits or a photo loads', () => {
		assert.equal(hasGallery(readView({ state: 'pending' }, ID)), true);
		assert.equal(hasGallery(view(photo(0, 'pending'), photo(1, 'idle'))), true);
		assert.equal(hasGallery(view(photo(0, 'ready'))), true);
	});

	it('shows nothing when each loaded photo failed (cap or error)', () => {
		assert.equal(hasGallery(view(photo(0, 'none'), photo(1, 'idle'))), false);
		assert.equal(hasGallery(readView({ state: 'none', reason: 'cap' }, ID)), false);
	});

	it('moves over the shown photos and wraps', () => {
		const v = view(photo(0, 'ready'), photo(1, 'none'), photo(2, 'idle'), photo(3, 'idle'));
		assert.deepEqual(shown(v).map((p) => p.index), [0, 2, 3]);
		assert.equal(step(v, 0, 1), 1);
		assert.equal(photoAt(v, 1)?.index, 2);
		assert.equal(step(v, 2, 1), 0);
		assert.equal(step(v, 0, -1), 2);
		// A position past the end gives the last photo.
		assert.equal(photoAt(v, 9)?.index, 3);
		assert.equal(photoAt(view(), 0), null);
	});

	it('polls only while something waits', () => {
		const v = view(photo(0, 'ready'), photo(1, 'pending'));
		assert.equal(needsPoll(v, photoAt(v, 0)), false);
		assert.equal(needsPoll(v, photoAt(v, 1)), true);
		assert.equal(needsPoll(readView({ state: 'pending' }, ID), null), true);
	});
});
