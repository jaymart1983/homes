// Unit tests of the Zillow link forms of the listing panel (Z-02, and the address form of 2026-11-20).
// The tests send no request. The e2e file e2e/portal-links.spec.ts has the other link rules.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { outsideLinks, parseProxyOrigin, proxyImage, zillowUrl } from '../../src/lib/listing/links.ts';

const ADDRESS_PAGE = 'https://www.zillow.com/homes/11289-S-Aqua-St,-South-Jordan,-UT-84009_rb/';

describe('zillowUrl', () => {
	it('accepts the zpid form and the address form', () => {
		for (const good of [
			'https://www.zillow.com/homedetails/12345678_zpid/',
			ADDRESS_PAGE,
			'https://www.zillow.com/homes/100-W-Test-St-Unit-5,-Salt-Lake-City,-UT-84101_rb/',
			'https://www.zillow.com/homes/1-Test-St,-UT-84101_rb/',
			'https://www.zillow.com/homes/1-Test-St,-Lehi,-UT_rb/'
		]) {
			assert.equal(zillowUrl(good), good);
		}
	});

	it('refuses each other form of the address link', () => {
		for (const bad of [
			// A query, a fragment or a different end.
			`${ADDRESS_PAGE}?searchQueryState=x`,
			`${ADDRESS_PAGE}#x`,
			'https://www.zillow.com/homes/11289-S-Aqua-St,-South-Jordan,-UT-84009_rb',
			'https://www.zillow.com/homes/11289-S-Aqua-St,-South-Jordan,-UT-84009_rb/x',
			'https://www.zillow.com/homes/11289-S-Aqua-St,-South-Jordan,-UT-84009/',
			'https://www.zillow.com/homes/for_sale/',
			// A different host, scheme, port or user.
			'https://www.zillow.com.evil.example.org/homes/11289-S-Aqua-St,-South-Jordan,-UT-84009_rb/',
			'https://evil.example.org/homes/11289-S-Aqua-St,-South-Jordan,-UT-84009_rb/',
			'https://zillow.com/homes/11289-S-Aqua-St,-South-Jordan,-UT-84009_rb/',
			'http://www.zillow.com/homes/11289-S-Aqua-St,-South-Jordan,-UT-84009_rb/',
			'https://www.zillow.com:8443/homes/11289-S-Aqua-St,-South-Jordan,-UT-84009_rb/',
			'https://user@www.zillow.com/homes/11289-S-Aqua-St,-South-Jordan,-UT-84009_rb/',
			// Path traversal and other path characters.
			'https://www.zillow.com/homes/../homedetails/1_zpid/,-UT_rb/',
			'https://www.zillow.com/homes/1-Test-St/..,-UT_rb/',
			'https://www.zillow.com/homes/1-Test-St%2F..,-UT_rb/',
			'https://www.zillow.com/homes/1-Test-St,-Salt-Lake-City,-UT-84101_rb/../../x_rb/',
			'https://www.zillow.com/homes//1-Test-St,-UT_rb/',
			'https://www.zillow.com/homes/1.Test.St,-UT_rb/',
			// A backslash.
			`https://www.zillow.com/homes/1-Test-St,-UT${String.fromCharCode(92)}_rb/`,
			'https://www.zillow.com/homes/1-Test St,-UT_rb/',
			'https://www.zillow.com/homes/1-Tëst-St,-UT_rb/',
			// The slug form: a house number first, 1 to 3 ",-" parts, no empty word.
			'https://www.zillow.com/homes/Lot-7-Test-Subdivision,-UT_rb/',
			'https://www.zillow.com/homes/1-Test-St-Salt-Lake-City-UT-84101_rb/',
			'https://www.zillow.com/homes/1-Test-St_rb/',
			'https://www.zillow.com/homes/1--Test-St,-UT_rb/',
			'https://www.zillow.com/homes/1-Test-St,,-UT_rb/',
			'https://www.zillow.com/homes/1-Test-St,-UT-_rb/',
			'https://www.zillow.com/homes/1-Test,-St,-Salt,-Lake,-UT_rb/',
			'https://www.zillow.com/homes/_rb/',
			'https://www.zillow.com/homes/',
			`https://www.zillow.com/homes/1-${'A'.repeat(200)},-UT_rb/`,
			`${ADDRESS_PAGE}\n`,
			` ${ADDRESS_PAGE}`,
			'',
			null,
			42
		]) {
			assert.equal(zillowUrl(bad), null, String(bad));
		}
	});

	it('gives the Zillow button for the address link, with a fixed label', () => {
		const links = outsideLinks({
			address_line: '11289 S Aqua St',
			city: 'South Jordan',
			state: 'UT',
			postal_code: '84009',
			portal_links: [{ scheme: 'zillow', label: '<b>x</b>', url: ADDRESS_PAGE }]
		});
		assert.deepEqual(
			links.filter((l) => l.key === 'zillow'),
			[{ key: 'zillow', label: 'Open in Zillow', url: ADDRESS_PAGE }]
		);
	});
});

describe('proxyImage', () => {
	it('accepts signed URLs from the default or configured proxy origin', () => {
		assert.equal(proxyImage('https://img.scoutguide.net/r/m/a.jpg?e=1&s=x'), 'https://img.scoutguide.net/r/m/a.jpg?e=1&s=x');
		assert.equal(
			proxyImage('https://photos.example.org/r/m/a.jpg?e=1&s=x', 'https://photos.example.org'),
			'https://photos.example.org/r/m/a.jpg?e=1&s=x'
		);
		assert.equal(proxyImage('https://img.scoutguide.net/r/m/a.jpg?e=1&s=x', 'https://photos.example.org'), null);
	});

	it('rejects portal hosts, plain http, ports, and paths as proxy origins', () => {
		for (const bad of [
			'',
			'http://photos.example.org',
			'https://photos.example.org:8443',
			'https://photos.example.org/x',
			'https://ssl.cdn-redfin.com',
			'https://photos.zillowstatic.com'
		]) {
			assert.equal(parseProxyOrigin(bad), 'https://img.scoutguide.net', bad);
		}
		assert.equal(parseProxyOrigin('https://PHOTOS.Example.ORG/'), 'https://photos.example.org');
	});
});
