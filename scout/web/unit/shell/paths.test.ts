// Unit tests of the shell path rules. The tests send no request.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { frameTitle, isMapPath } from '../../src/lib/shell/paths.ts';

describe('isMapPath', () => {
	it('accepts the map path only', () => {
		assert.equal(isMapPath('/'), true);
		for (const p of ['/feed', '/profile', '/admin/settings', '/l/3', '/map']) assert.equal(isMapPath(p), false, p);
	});
});

describe('frameTitle', () => {
	it('gives the title of each page', () => {
		const cases: [string, string][] = [
			['/profile', 'Profile'],
			['/mortgage', 'Mortgage'],
			['/feed', 'Feed'],
			['/feed/news', 'Feed'],
			['/admin/settings', 'Admin'],
			['/admin/data/review', 'Admin'],
			['/settings/agents', 'Settings'],
			['/listing/4/photos', 'Photos'],
			['/e/9', 'Event'],
			['/p/9', 'Place']
		];
		for (const [p, t] of cases) assert.equal(frameTitle(p), t, p);
	});

	it('does not match a path that only starts with the same letters', () => {
		assert.equal(frameTitle('/feeds'), 'Scout Guide');
		assert.equal(frameTitle('/places'), 'Scout Guide');
	});
});
