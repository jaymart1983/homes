// Unit tests of the File view helpers (round 4): sections, the lead text, initials and author colors.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { AUTHOR_COLORS, authorColor, initials, leadText, splitSections } from '../../src/lib/files/sections.ts';

describe('File sections', () => {
	it('splits at "## " headings and keeps fenced code', () => {
		const text = 'Intro.\n\n## Schools\nGood.\n```\n## not a heading\n```\n## Commute ##\nShort.';
		const { intro, sections } = splitSections(text);
		assert.equal(intro, 'Intro.');
		assert.deepEqual(
			sections.map((s) => s.heading),
			['Schools', 'Commute']
		);
		assert.match(sections[0].body, /## not a heading/);
	});

	it('the lead is the intro, else the first section', () => {
		assert.equal(leadText('Intro.\n## A\nx'), 'Intro.');
		assert.equal(leadText('## A\nx\n## B\ny'), '## A\n\nx');
		assert.equal(leadText(''), '');
	});

	it('initials and author colors', () => {
		assert.equal(initials('Jason Smith'), 'JS');
		assert.equal(initials('anna'), 'A');
		assert.equal(initials('AiF'), 'AiF');
		assert.equal(authorColor('user', 1, [1, 2]), AUTHOR_COLORS[0]);
		assert.equal(authorColor('user', 2, [1, 2]), AUTHOR_COLORS[1]);
		assert.equal(authorColor('aif', null, [1, 2]), AUTHOR_COLORS[3]);
	});
});

import { listingIds, pickIds } from '../../src/lib/files/sections.ts';

describe('listing cards of a text', () => {
	it('takes one listing for each list or table line, 3 or more', () => {
		const text = 'Top picks:\n- [[listing:4]] big yard, near [[listing:9]]\n- [[listing:5]]\n1. [[listing:6]] views\n| [[listing:7]] | x |';
		assert.deepEqual(pickIds(text), [4, 5, 6, 7]);
		assert.deepEqual(pickIds('- [[listing:1]]\n- [[listing:2]]'), []);
		assert.deepEqual(pickIds('See [[listing:1]], [[listing:2]] and [[listing:3]].'), []);
	});
	it('finds each listing chip once', () => {
		assert.deepEqual(listingIds('[[listing:3]] and [[listing:1]], again [[listing:3]]'), [3, 1]);
	});
});
