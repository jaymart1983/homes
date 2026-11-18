// Unit tests of the number field with thousands separators (owner, 2026-11-18).
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { groupDigits, parseGrouped, regroup } from '../../src/lib/components/grouped.ts';

describe('grouped number field', () => {
	it('groups the digits with commas', () => {
		assert.equal(groupDigits('700000'), '700,000');
		assert.equal(groupDigits('1234567'), '1,234,567');
		assert.equal(groupDigits('007'), '7');
		assert.equal(groupDigits(''), '');
	});

	it('keeps the caret after the same digit', () => {
		// "70000|" plus "0" typed at the end.
		assert.deepEqual(regroup('700000', 6), { text: '700,000', caret: 7 });
		// A 9 typed after the 2 of "1,234": the caret stays after the 9.
		assert.deepEqual(regroup('1,2934', 4), { text: '12,934', caret: 4 });
		// A comma deleted: the caret stays after the same digit.
		assert.deepEqual(regroup('700000', 3), { text: '700,000', caret: 3 });
		assert.deepEqual(regroup('', 0), { text: '', caret: 0 });
	});

	it('reads the text back as a number', () => {
		assert.equal(parseGrouped('700,000'), 700000);
		assert.equal(parseGrouped(''), null);
		assert.equal(parseGrouped('1,2a3'), 123);
	});
});
