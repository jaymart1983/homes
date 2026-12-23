// Unit tests of the photo roll index rules. The tests send no request.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { addressLine, keyStep, parseIndex, rollQuery, statusText, stepIndex } from '../../src/lib/listing/photoRoll.ts';

describe('parseIndex', () => {
	it('reads a valid index', () => {
		assert.equal(parseIndex('0', 5), 0);
		assert.equal(parseIndex('3', 5), 3);
	});

	it('gives 0 for a missing or bad value', () => {
		for (const v of [null, undefined, '', '-1', '1.5', 'x', '2a', ' 2', '9999999']) assert.equal(parseIndex(v, 5), 0, String(v));
	});

	it('gives the last photo for a value past the end', () => {
		assert.equal(parseIndex('5', 5), 4);
		assert.equal(parseIndex('99', 3), 2);
	});

	it('gives 0 when there is no photo', () => {
		assert.equal(parseIndex('3', 0), 0);
	});
});

describe('stepIndex', () => {
	it('moves forward and back', () => {
		assert.equal(stepIndex(1, 1, 5), 2);
		assert.equal(stepIndex(1, -1, 5), 0);
	});

	it('wraps at the two ends', () => {
		assert.equal(stepIndex(4, 1, 5), 0);
		assert.equal(stepIndex(0, -1, 5), 4);
	});

	it('keeps an index in range with step 0', () => {
		assert.equal(stepIndex(-1, 0, 3), 2);
		assert.equal(stepIndex(3, 0, 3), 0);
		assert.equal(stepIndex(2, 0, 0), 0);
	});
});

describe('keyStep', () => {
	it('maps the arrow keys only', () => {
		assert.equal(keyStep('ArrowRight'), 1);
		assert.equal(keyStep('ArrowLeft'), -1);
		for (const k of ['ArrowUp', 'ArrowDown', 'Enter', 'a']) assert.equal(keyStep(k), 0, k);
	});
});

describe('rollQuery', () => {
	it('makes the query of an index', () => {
		assert.equal(rollQuery(3), '?i=3');
		assert.equal(rollQuery(-2), '?i=0');
	});
});

describe('addressLine and statusText', () => {
	it('joins the address parts and skips empty parts', () => {
		assert.equal(addressLine({ address_line: '1 Test St', unit: '4', city: 'Salt Lake City', state: 'UT', postal_code: '84101' }), '1 Test St, Unit 4, Salt Lake City, UT 84101');
		assert.equal(addressLine({ address_line: '1 Test St', unit: null, city: '', state: 'UT', postal_code: null }), '1 Test St, UT');
	});

	it('gives the status label', () => {
		assert.equal(statusText('coming_soon'), 'Coming soon');
		assert.equal(statusText('odd'), 'odd');
		assert.equal(statusText(null), '');
	});
});
