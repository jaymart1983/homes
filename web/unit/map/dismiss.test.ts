// Unit tests of the outside test of the pop-up dismiss action. The tests use no DOM.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { isOutside } from '../../src/lib/components/dismiss.ts';

/** A fake element. It contains the listed children and matches the listed selectors. */
function el(matches: string[] = [], children: unknown[] = []) {
	return {
		contains: (o: unknown) => children.includes(o),
		closest: (s: string) => (matches.includes(s) ? {} : null)
	};
}

describe('pop-up outside test', () => {
	const inner = el();
	const pop = el([], [inner]);

	it('a press inside the pop-up does not close it', () => {
		assert.equal(isOutside(pop, inner), false);
	});

	it('a press on the map closes the pop-up', () => {
		assert.equal(isOutside(pop, el()), true);
	});

	it('a press on the toggle button does not close the pop-up', () => {
		const pill = el(['[data-testid="pill-bar"]']);
		assert.equal(isOutside(pop, pill, '[data-testid="pill-bar"]'), false);
		assert.equal(isOutside(pop, pill), true);
	});

	it('a press in an open dialog does not close the pop-up', () => {
		assert.equal(isOutside(pop, el(['dialog[open]'])), false);
	});

	it('a target with no closest (a text node or the window) is outside', () => {
		assert.equal(isOutside(pop, {}), true);
		assert.equal(isOutside(pop, null), false);
	});
});
