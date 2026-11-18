// Unit tests of the temporary rate token of the rich text (mortgage, owner 2026-11-18).
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { parseInline } from '../../src/lib/text/richtext.ts';

describe('temp token', () => {
	it('gives the text and the tip as plain text', () => {
		const out = parseInline('Year 1 at [[temp:4.4% year 1|Temporary discounted rate: 2 points below]] then **6.4%**', 'https://x.test');
		assert.deepEqual(out[1], { t: 'temp', text: '4.4% year 1', tip: 'Temporary discounted rate: 2 points below' });
		assert.equal(out[2].t, 'text');
		assert.equal(out[3].t, 'bold');
	});

	it('leaves a bad token as text', () => {
		assert.deepEqual(parseInline('[[temp:no tip]]', 'https://x.test'), [{ t: 'text', text: '[[temp:no tip]]' }]);
	});
});
