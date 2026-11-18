// Tests of the link rules (src/links.ts). PLAN.md section 7.5.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { appPathFromUrl, decideLink, isDeepLinkPath, safeAppPath } from '../src/links.ts';

test('safeAppPath accepts app paths with query and fragment', () => {
	assert.equal(safeAppPath('/l/123'), '/l/123');
	assert.equal(safeAppPath('/map?c=40.76,-111.89,13&layers=listings&sel=listing:5'), '/map?c=40.76,-111.89,13&layers=listings&sel=listing:5');
	assert.equal(safeAppPath('/mail/thread/abc#m2'), '/mail/thread/abc#m2');
	assert.equal(safeAppPath('/'), '/');
});

test('safeAppPath refuses paths that leave the app or are not views', () => {
	for (const bad of [
		'',
		'l/1',
		'//evil.example/l/1',
		'/\\evil.example',
		'https://app.scoutguide.net/l/1',
		'javascript:alert(1)',
		'/l/1\n',
		'/api/listings',
		'/api',
		'/mcp',
		'/oauth/authorize',
		'/.well-known/apple-app-site-association',
		'/healthz',
		'/l/../api/x',
		'/' + 'a'.repeat(2048),
		42,
		null,
		undefined
	]) {
		assert.equal(safeAppPath(bad), null, `refused: ${String(bad).slice(0, 40)}`);
	}
});

test('appPathFromUrl accepts only https on the exact app host', () => {
	assert.equal(appPathFromUrl('https://app.scoutguide.net/l/42'), '/l/42');
	assert.equal(appPathFromUrl('https://APP.scoutguide.net/p/7?x=1'), '/p/7?x=1');
	assert.equal(appPathFromUrl('https://app.scoutguide.net'), '/');
	for (const bad of [
		'http://app.scoutguide.net/l/1',
		'https://app.scoutguide.net:8443/l/1',
		'https://app.scoutguide.net.evil.example/l/1',
		'https://evil.example/l/1',
		'https://user:pw@app.scoutguide.net/l/1',
		'https://content.scoutguide.net/l/1',
		'https://app.scoutguide.net/api/x',
		'scoutguide://l/1',
		'not a url',
		undefined
	]) {
		assert.equal(appPathFromUrl(bad), null, `refused: ${String(bad)}`);
	}
});

test('isDeepLinkPath matches the section 7.5 forms', () => {
	for (const ok of ['/l/123', '/p/abc_1', '/e/9', '/a/sugar-house', '/map', '/map?c=1,2,3']) {
		assert.ok(isDeepLinkPath(ok), ok);
	}
	for (const no of ['/', '/l/', '/l/1/2', '/a/Sugar House', '/settings', '/mapx', '/n/4', '/s/77']) {
		assert.ok(!isDeepLinkPath(no), no);
	}
});

test('decideLink: links to other hosts open in the system app', () => {
	assert.deepEqual(decideLink('https://www.example.org/a', true), { kind: 'external' });
	assert.deepEqual(decideLink('https://www.example.org/a', false), { kind: 'external' });
	assert.deepEqual(decideLink('http://app.scoutguide.net/l/1', true), { kind: 'external' });
	assert.deepEqual(decideLink('https://app.scoutguide.net.evil.example/l/1', true), { kind: 'external' });
	assert.deepEqual(decideLink('mailto:someone@example.org', false), { kind: 'external' });
	assert.deepEqual(decideLink('tel:+18015550100', true), { kind: 'external' });
});

test('decideLink: app links stay in the app', () => {
	assert.deepEqual(decideLink('https://app.scoutguide.net/l/1', true), { kind: 'default' });
	assert.deepEqual(decideLink('https://app.scoutguide.net/l/1', false), { kind: 'in-app', path: '/l/1' });
	// A sub-frame link to an API route opens in Safari, not in the mail frame.
	assert.deepEqual(decideLink('https://app.scoutguide.net/api/x', false), { kind: 'external' });
});

test('decideLink: local and inline schemes keep the default behavior', () => {
	for (const u of ['capacitor://localhost/offline.html', 'about:blank', 'blob:https://app.scoutguide.net/1', 'data:text/plain,x', 'not a url']) {
		assert.deepEqual(decideLink(u, false), { kind: 'default' }, u);
	}
});
