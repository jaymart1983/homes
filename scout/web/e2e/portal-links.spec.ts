// Z-02 text rules of the listing panel links and the subtype badge (no browser).
// OWNER-DECISIONS.md, "Open in Zillow or Redfin": the panel has only these portal link forms.
// - Redfin: https://www.redfin.com + the stored Redfin path.
// - Zillow: https://www.zillow.com/homedetails/<zpid>_zpid/.
// - Zillow with no zpid (2026-11-20): https://www.zillow.com/homes/<address slug>_rb/.
import { expect, test } from '@playwright/test';
import { outsideLinks, redfinUrl, subtypeBadge, zillowUrl } from '../src/lib/listing/links';

const REDFIN_PAGE = 'https://www.redfin.com/UT/Salt-Lake-City/1-Test-St-84101/home/91000001';
const ZILLOW_PAGE = 'https://www.zillow.com/homedetails/12345678_zpid/';
const ZILLOW_ADDRESS_PAGE = 'https://www.zillow.com/homes/11289-S-Aqua-St,-South-Jordan,-UT-84009_rb/';
const BASE = { address_line: '1 Test St', city: 'Salt Lake City', state: 'UT', postal_code: '84101', lat: 40.76, lon: -111.88 };

function links(portal: unknown) {
	return outsideLinks({ ...BASE, portal_links: portal });
}

test.describe('portal link forms', () => {
	test('the Redfin form: the origin and a plain stored path', () => {
		expect(redfinUrl(REDFIN_PAGE)).toBe(REDFIN_PAGE);
		expect(redfinUrl('https://www.redfin.com/ID/Boise/2-Oak-Ave-83702/unit-4/home/55')).toBe('https://www.redfin.com/ID/Boise/2-Oak-Ave-83702/unit-4/home/55');
		for (const bad of [
			'http://www.redfin.com/UT/x/home/1',
			'https://redfin.com/UT/x/home/1',
			'https://www.redfin.com',
			'https://www.redfin.com/',
			'https://www.redfin.com//evil.example.org/x',
			'https://www.redfin.com.evil.example.org/UT/x/home/1',
			'https://www.redfin.com@evil.example.org/UT/x/home/1',
			'https://www.redfin.com:8443/UT/x/home/1',
			'https://www.redfin.com/UT/x/home/1?utm=1',
			'https://www.redfin.com/UT/x/home/1#photos',
			'https://www.redfin.com/UT/../stingray/api',
			'https://www.redfin.com/UT/x/home/1\n',
			' https://www.redfin.com/UT/x/home/1',
			'https://www.redfin.com/UT/x y/home/1',
			'https://www.redfin.com/UT/x\\home/1',
			'https://ssl.cdn-redfin.com/photo/48/a_0.jpg',
			'https://www.redfin.com/photo/48/a_0.jpg',
			`https://www.redfin.com/${'a'.repeat(401)}`,
			'javascript:alert(1)',
			'',
			null,
			42,
			{ url: REDFIN_PAGE }
		]) {
			expect(redfinUrl(bad), String(bad)).toBeNull();
		}
	});

	test('the Zillow form: only /homedetails/<zpid>_zpid/', () => {
		expect(zillowUrl(ZILLOW_PAGE)).toBe(ZILLOW_PAGE);
		expect(zillowUrl('https://www.zillow.com/homedetails/1_zpid/')).toBe('https://www.zillow.com/homedetails/1_zpid/');
		for (const bad of [
			'https://www.zillow.com/homedetails/12345678_zpid',
			'https://www.zillow.com/homedetails/12345678_zpid/?mmlb=g,0',
			'https://www.zillow.com/homedetails/12345678_zpid/#image-lightbox',
			'https://www.zillow.com/homedetails/1-Test-St-Salt-Lake-City-UT-84101/12345678_zpid/',
			'https://www.zillow.com/homedetails/_zpid/',
			'https://www.zillow.com/homedetails/12a45_zpid/',
			'https://www.zillow.com/homedetails/-1_zpid/',
			'https://www.zillow.com/homedetails/1234567890123_zpid/',
			'https://www.zillow.com/homedetails/١٢٣_zpid/',
			'https://www.zillow.com/homes/1-Test-St-Salt-Lake-City-UT-84101_rb/',
			'https://www.zillow.com/community/plan/12345678_zpid/',
			'http://www.zillow.com/homedetails/12345678_zpid/',
			'https://zillow.com/homedetails/12345678_zpid/',
			'https://www.zillow.com.evil.example.org/homedetails/12345678_zpid/',
			'https://photos.zillowstatic.com/fp/abc123-p_e.jpg',
			'https://www.zillow.com/homedetails/12345678_zpid/\n',
			'',
			null,
			12345678
		]) {
			expect(zillowUrl(bad), String(bad)).toBeNull();
		}
	});

	test('the panel shows a portal button only for a link in one of the link forms', () => {
		const all = links([
			{ scheme: 'redfin', label: 'Redfin', url: REDFIN_PAGE },
			{ scheme: 'zillow', label: 'Zillow', url: ZILLOW_PAGE }
		]);
		expect(all.map((l) => [l.key, l.label, l.url])).toEqual([
			['redfin', 'Open in Redfin', REDFIN_PAGE],
			['zillow', 'Open in Zillow', ZILLOW_PAGE],
			['google_maps', 'Open in Google Maps', 'https://www.google.com/maps/search/?api=1&query=1%20Test%20St%2C%20Salt%20Lake%20City%2C%20UT%2084101']
		]);
		// No Zillow link in the data: no Zillow button. The panel never builds a Zillow link itself.
		expect(links([{ scheme: 'redfin', label: 'Redfin', url: REDFIN_PAGE }]).map((l) => l.key)).toEqual(['redfin', 'google_maps']);
		expect(links([{ scheme: 'zillow', label: 'Zillow', url: ZILLOW_PAGE }]).map((l) => l.key)).toEqual(['zillow', 'google_maps']);
		// The address link of a listing with no zpid gives the Zillow button too.
		expect(links([{ scheme: 'zillow', label: 'Zillow', url: ZILLOW_ADDRESS_PAGE }]).map((l) => [l.key, l.label, l.url])).toEqual([
			['zillow', 'Open in Zillow', ZILLOW_ADDRESS_PAGE],
			['google_maps', 'Open in Google Maps', 'https://www.google.com/maps/search/?api=1&query=1%20Test%20St%2C%20Salt%20Lake%20City%2C%20UT%2084101']
		]);
		expect(links(undefined).map((l) => l.key)).toEqual(['google_maps']);
		// A scheme and a URL of two different portals give no button.
		expect(links([{ scheme: 'zillow', label: 'Zillow', url: REDFIN_PAGE }, { scheme: 'redfin', label: 'Redfin', url: ZILLOW_PAGE }]).map((l) => l.key)).toEqual(['google_maps']);
		// Each other portal and each bad row give no button.
		expect(
			links([
				{ scheme: 'realtor', label: 'Realtor.com', url: 'https://www.realtor.com/realestateandhomes-detail/1-Test-St' },
				{ scheme: 'redfin', label: 'Redfin', url: 'https://evil.example.org/UT/x/home/1' },
				{ scheme: 'zillow', label: 'Zillow', url: 'https://www.zillow.com/homes/1-Test-St_rb/' },
				null,
				'https://www.redfin.com/UT/x/home/1',
				{ scheme: 'redfin' }
			]).map((l) => l.key)
		).toEqual(['google_maps']);
		// The first good row of a portal wins. The panel has one button for each portal.
		const two = links([
			{ scheme: 'zillow', label: 'Zillow', url: 'https://www.zillow.com/homedetails/bad_zpid/' },
			{ scheme: 'zillow', label: 'Zillow', url: ZILLOW_PAGE },
			{ scheme: 'zillow', label: 'Zillow', url: 'https://www.zillow.com/homedetails/999_zpid/' }
		]);
		expect(two.filter((l) => l.key === 'zillow').map((l) => l.url)).toEqual([ZILLOW_PAGE]);
	});

	test('the label of a button never comes from the data', () => {
		const all = links([{ scheme: 'redfin', label: '<b>Free money</b>', url: REDFIN_PAGE }]);
		expect(all[0].label).toBe('Open in Redfin');
	});
});

test.describe('subtype badge', () => {
	test('FSBO, auction and new construction have a badge. Each other subtype has none', () => {
		expect(subtypeBadge({ zillow_subtype: 'fsbo' })).toEqual({ key: 'fsbo', label: 'FSBO', title: 'For sale by owner (Zillow)' });
		expect(subtypeBadge({ zillow_subtype: 'auction' })).toEqual({ key: 'auction', label: 'Auction', title: 'Auction (Zillow)' });
		expect(subtypeBadge({ zillow_subtype: 'new_construction' })).toEqual({ key: 'new_construction', label: 'New construction', title: 'New construction (Zillow)' });
		for (const none of ['agent', 'bank_owned', 'builder_plan', 'FSBO', 'toString', '__proto__', 'constructor', '', null, undefined, 1, {}]) {
			expect(subtypeBadge({ zillow_subtype: none }), String(none)).toBeNull();
		}
		// The badge comes from the Zillow subtype only. The listing kind of a different source gives no badge.
		expect(subtypeBadge({ listing_kind: 'fsbo' })).toBeNull();
	});
});
