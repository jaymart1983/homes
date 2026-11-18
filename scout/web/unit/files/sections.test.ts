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
