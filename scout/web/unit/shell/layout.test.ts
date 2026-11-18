// Unit tests of the floating map layout (owner, 2026-11-18): the File width and the map insets.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { airWidth, fileMax, fileWidth, filesWidth, listingWidth, mapInsets } from '../../src/lib/shell/layout.ts';

const desk = { width: 1440, height: 900, fileOpen: false, listingOpen: false, airOpen: false };

describe('floating map layout', () => {
	it('makes the File window about half the window wide', () => {
		assert.equal(fileWidth(1440), 720);
		assert.ok(fileWidth(820) + 72 + 12 <= 820 - 16);
	});

	it('covers the tile peek and the top bar when no panel is open', () => {
		assert.deepEqual(mapInsets(desk), { left: 0, right: 72, top: 60, bottom: 0 });
	});

	it('adds the File window, the listing panel and the AiR chat', () => {
		assert.equal(mapInsets({ ...desk, fileOpen: true }).right, filesWidth(1440, true));
		assert.equal(mapInsets({ ...desk, fileOpen: true, listingOpen: true }).right, 8 + filesWidth(1440, true) + 380);
		assert.equal(mapInsets({ ...desk, airOpen: true }).left, 398);
	});

	it('keeps a free part of the map on a small window', () => {
		const p = mapInsets({ ...desk, width: 900, fileOpen: true, listingOpen: true, airOpen: true });
		assert.ok(900 - p.left - p.right >= 120);
	});

	it('uses the bottom edge on a phone', () => {
		const phone = { ...desk, width: 375, height: 812 };
		assert.deepEqual(mapInsets(phone), { left: 0, right: 0, top: 108, bottom: 58 });
		const p = mapInsets({ ...phone, fileOpen: true });
		assert.ok(p.bottom > 500);
		assert.equal(812 - p.top - p.bottom, 120);
	});
});

describe('half-pulled tiles', () => {
	it('move the File window and the listing panel left by the pull', () => {
		const base = mapInsets({ ...desk, fileOpen: true, listingOpen: true });
		const pulled = mapInsets({ ...desk, fileOpen: true, listingOpen: true, pull: 114 });
		assert.equal(pulled.right - base.right, 114);
		assert.equal(filesWidth(1440, false, 114), 72 + 114);
	});
});

describe('dragged panel widths', () => {
	it('keep each width between its first width and a maximum', () => {
		assert.equal(fileWidth(1440, 0), 720);
		assert.equal(fileWidth(1440, 900), 900);
		assert.equal(fileWidth(1440, 5000), fileMax(1440));
		assert.equal(fileMax(1440), 1080);
		assert.equal(listingWidth(0), 380);
		assert.equal(listingWidth(500), 500);
		assert.equal(listingWidth(2000), 720);
		assert.equal(airWidth(1440, 100), 380);
		assert.equal(airWidth(1440, 600), 600);
	});

	it('move the map center with the dragged widths', () => {
		const p = mapInsets({ ...desk, listingOpen: true, airOpen: true, wants: { listing: 500, air: 500 } });
		assert.equal(p.right, 8 + 72 + 500);
		assert.equal(p.left, 10 + 500 + 8);
	});
});
