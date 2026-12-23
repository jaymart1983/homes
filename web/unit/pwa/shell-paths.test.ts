// Unit tests of the service worker path rule. The tests send no request.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { isAppPath } from '../../src/lib/pwa/shell-paths.ts';

describe('isAppPath', () => {
	it('accepts the app routes', () => {
		for (const p of ['/', '/feed', '/plan', '/settings', '/more', '/l/12', '/map', '/n/3', '/data/tables', '/jobs']) {
			assert.equal(isAppPath(p), true, p);
		}
	});

	it('refuses the server pages and the server endpoints', () => {
		const paths = [
			'/authorize',
			'/authorize/',
			'/token',
			'/register',
			'/revoke',
			'/mcp',
			'/mcp/',
			'/mcp/messages',
			'/healthz',
			'/auth/google/start',
			'/auth/google/callback',
			'/auth/sso/handoff',
			'/auth/sso/launch',
			'/auth/config',
			'/api/me',
			'/api/listings.geojson',
			'/tiles/utah/1/2/3.mvt',
			'/.well-known/jwks.json',
			'/.well-known/oauth-authorization-server',
			'/.well-known/oauth-protected-resource/mcp'
		];
		for (const p of paths) assert.equal(isAppPath(p), false, p);
	});

	it('does not refuse an app route that only starts with the same letters', () => {
		for (const p of ['/tokens', '/registered', '/mcp-help', '/authorized', '/apiary', '/tiles']) {
			assert.equal(isAppPath(p), true, p);
		}
	});
});
