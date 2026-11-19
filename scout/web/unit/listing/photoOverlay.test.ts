// Unit tests of the photo overlay layout and index rules and of the hover card rules. The tests send no request.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { gridColumns, gridMove, isPlainClick, overlayKey, overlayLayout, paneColumns, preloadOrder, swipeStep, STACK_BELOW, zoomOrigin } from '../../src/lib/listing/photoOverlay.ts';
import { peekPosition, PEEK_GAP, PEEK_W, previewPlace, previewRatio } from '../../src/lib/listing/peek.ts';
import { clampPan, MAX_ZOOM, NO_ZOOM, panBy, toggleAt, wheelFactor, zoomAt } from '../../src/lib/listing/zoom.ts';
import { HoverDelay, HOVER_MS, TOUCH_GRACE_MS, type PeekData, type Timers } from '../../src/lib/map/listingHover.ts';

describe('overlayLayout', () => {
	it('stacks below 768 px and splits from 768 px', () => {
		assert.equal(STACK_BELOW, 768);
		assert.equal(overlayLayout(375), 'stack');
		assert.equal(overlayLayout(767), 'stack');
		assert.equal(overlayLayout(768), 'split');
		assert.equal(overlayLayout(1440), 'split');
	});
});

describe('overlayKey', () => {
	it('moves with the arrows and wraps at the ends', () => {
		assert.equal(overlayKey('ArrowRight', 0, 3), 1);
		assert.equal(overlayKey('ArrowRight', 2, 3), 0);
		assert.equal(overlayKey('ArrowLeft', 0, 3), 2);
	});

	it('goes to the ends with Home and End', () => {
		assert.equal(overlayKey('Home', 2, 5), 0);
		assert.equal(overlayKey('End', 0, 5), 4);
	});

	it('ignores other keys and an empty list', () => {
		assert.equal(overlayKey('a', 1, 3), null);
		assert.equal(overlayKey('Enter', 1, 3), null);
		assert.equal(overlayKey('ArrowRight', 0, 0), null);
	});
});

describe('preloadOrder', () => {
	it('gives the next photo, then the previous photo', () => {
		assert.deepEqual(preloadOrder(0, 5), [1, 4]);
		assert.deepEqual(preloadOrder(4, 5), [0, 3]);
		assert.deepEqual(preloadOrder(2, 5), [3, 1]);
	});

	it('gives one photo for a list of two and none for one photo', () => {
		assert.deepEqual(preloadOrder(0, 2), [1]);
		assert.deepEqual(preloadOrder(0, 1), []);
		assert.deepEqual(preloadOrder(0, 0), []);
	});
});

describe('swipeStep', () => {
	it('gives the next photo for a swipe to the left', () => {
		assert.equal(swipeStep(-60, 5), 1);
		assert.equal(swipeStep(60, -5), -1);
	});

	it('ignores a short or a mostly vertical move', () => {
		assert.equal(swipeStep(-30, 0), 0);
		assert.equal(swipeStep(-50, 80), 0);
		assert.equal(swipeStep(50, 50), 0);
	});
});

describe('isPlainClick', () => {
	const click = { button: 0, ctrlKey: false, metaKey: false, shiftKey: false, altKey: false };
	it('is true for a primary click with no modifier key', () => {
		assert.equal(isPlainClick(click), true);
	});
	it('is false for a middle click or a modifier key', () => {
		assert.equal(isPlainClick({ ...click, button: 1 }), false);
		for (const k of ['ctrlKey', 'metaKey', 'shiftKey', 'altKey'] as const) assert.equal(isPlainClick({ ...click, [k]: true }), false, k);
	});
});

describe('peekPosition', () => {
	it('shows the card right of the pointer, centered on it', () => {
		assert.deepEqual(peekPosition(100, 300, 170, 1280, 800), { left: 100 + PEEK_GAP, top: 215 });
	});

	it('moves the card left of the pointer at the right edge', () => {
		assert.equal(peekPosition(1200, 300, 170, 1280, 800).left, 1200 - PEEK_GAP - PEEK_W);
	});

	it('keeps the card inside the window', () => {
		assert.equal(peekPosition(100, 10, 170, 1280, 800).top, 8);
		assert.equal(peekPosition(100, 795, 170, 1280, 800).top, 800 - 170 - 8);
		assert.equal(peekPosition(5, 300, 170, 200, 800).left, 8);
	});
});

/** Fake timers: the test moves the clock by hand. */
function fakeTimers() {
	let now = 1_000;
	let jobs: { at: number; fn: () => void; id: number }[] = [];
	let next = 1;
	const timers: Timers = {
		set: (fn, ms) => {
			const id = next++;
			jobs.push({ at: now + ms, fn, id });
			return id;
		},
		clear: (h) => {
			jobs = jobs.filter((j) => j.id !== h);
		},
		now: () => now
	};
	function advance(ms: number) {
		now += ms;
		const due = jobs.filter((j) => j.at <= now);
		jobs = jobs.filter((j) => j.at > now);
		for (const j of due) j.fn();
	}
	return { timers, advance };
}

function data(id: number, x = 10): PeekData {
	return { id, x, y: 20, price: '$1', address: 'A', facts: 'F' };
}

describe('HoverDelay', () => {
	it('shows the card only after the delay', () => {
		const { timers, advance } = fakeTimers();
		const seen: (number | null)[] = [];
		const h = new HoverDelay((d) => seen.push(d?.id ?? null), HOVER_MS, timers);
		h.move(data(1));
		advance(HOVER_MS - 1);
		assert.deepEqual(seen, []);
		advance(1);
		assert.deepEqual(seen, [1]);
	});

	it('shows no card for a sweep across pins', () => {
		const { timers, advance } = fakeTimers();
		const seen: (number | null)[] = [];
		const h = new HoverDelay((d) => seen.push(d?.id ?? null), HOVER_MS, timers);
		h.move(data(1));
		advance(50);
		h.move(data(2));
		advance(50);
		h.hide();
		advance(500);
		assert.deepEqual(seen, []);
	});

	it('follows the pointer on the same pin and hides on leave', () => {
		const { timers, advance } = fakeTimers();
		const seen: (PeekData | null)[] = [];
		const h = new HoverDelay((d) => seen.push(d), HOVER_MS, timers);
		h.move(data(1, 10));
		advance(HOVER_MS);
		h.move(data(1, 30));
		assert.equal(seen.at(-1)?.x, 30);
		h.hide();
		assert.equal(seen.at(-1), null);
	});

	it('shows no card for the mouse events after a touch', () => {
		const { timers, advance } = fakeTimers();
		const seen: (number | null)[] = [];
		const h = new HoverDelay((d) => seen.push(d?.id ?? null), HOVER_MS, timers);
		h.touch();
		h.move(data(1));
		advance(HOVER_MS);
		assert.deepEqual(seen, []);
		advance(TOUCH_GRACE_MS);
		h.move(data(1));
		advance(HOVER_MS);
		assert.deepEqual(seen, [1]);
	});
});

describe('gridColumns', () => {
	it('gives 2 on a phone and about 4 on a desktop', () => {
		assert.equal(gridColumns(390, 'stack'), 2);
		assert.equal(gridColumns(1280, 'split'), 4);
		assert.equal(gridColumns(800, 'split'), 3);
		assert.equal(gridColumns(2560, 'split'), 6);
	});
});

describe('gridMove', () => {
	it('moves one tile sideways and stops at the ends', () => {
		assert.equal(gridMove('ArrowRight', 0, 10, 4), 1);
		assert.equal(gridMove('ArrowRight', 9, 10, 4), 9);
		assert.equal(gridMove('ArrowLeft', 0, 10, 4), 0);
	});

	it('moves one row up and down, and stays with no tile there', () => {
		assert.equal(gridMove('ArrowDown', 1, 10, 4), 5);
		assert.equal(gridMove('ArrowDown', 7, 10, 4), 7);
		assert.equal(gridMove('ArrowUp', 5, 10, 4), 1);
		assert.equal(gridMove('ArrowUp', 2, 10, 4), 2);
	});

	it('goes to the ends with Home and End and ignores other keys', () => {
		assert.equal(gridMove('End', 0, 10, 4), 9);
		assert.equal(gridMove('Home', 7, 10, 4), 0);
		assert.equal(gridMove('Enter', 3, 10, 4), null);
		assert.equal(gridMove('ArrowRight', 0, 0, 4), null);
	});
});

describe('zoomOrigin', () => {
	const view = { left: 0, top: 0, right: 1000, bottom: 600 };
	it('grows from the center in the middle of the grid', () => {
		assert.equal(zoomOrigin({ left: 400, top: 200, right: 600, bottom: 333 }, view), 'center center');
	});
	it('grows away from a near edge', () => {
		assert.equal(zoomOrigin({ left: 10, top: 10, right: 210, bottom: 143 }, view), 'left top');
		assert.equal(zoomOrigin({ left: 790, top: 460, right: 990, bottom: 593 }, view), 'right bottom');
	});
});

describe('pane grid', () => {
	it('has 4 tiles in each row, 3 on a phone', () => {
		assert.equal(paneColumns(1280), 4);
		assert.equal(paneColumns(390), 3);
	});
});

describe('previewPlace', () => {
	const area = { left: 900, top: 300, right: 1248, bottom: 450 };
	it('shows the preview above the tile with a gap, as wide as the photo area', () => {
		const p = previewPlace({ left: 900, top: 400, right: 984, bottom: 456 }, area, 1280, 800);
		assert.deepEqual(p, { left: 900, top: 400 - 16 - 218, width: 348, height: 218, below: false });
	});
	it('shows the preview below the tile with no room above', () => {
		const p = previewPlace({ left: 900, top: 120, right: 984, bottom: 176 }, area, 1280, 800);
		assert.equal(p.below, true);
		assert.equal(p.top, 176 + 16);
	});
	it('stays inside the window', () => {
		const p = previewPlace({ left: 0, top: 400, right: 84, bottom: 456 }, { left: -20, top: 0, right: 2000, bottom: 0 }, 1280, 800);
		assert.equal(p.left, 8);
		assert.equal(p.width, 1280 - 16);
	});
});

describe('zoom', () => {
	it('zooms around the point and keeps that point in place', () => {
		const z = zoomAt(NO_ZOOM, 2, 100, 50, 400, 300);
		assert.deepEqual(z, { s: 2, x: -100, y: -50 });
	});
	it('stays between 1 and the maximum scale', () => {
		assert.deepEqual(zoomAt(NO_ZOOM, 0.5, 100, 50, 400, 300), NO_ZOOM);
		assert.equal(zoomAt(NO_ZOOM, 100, 0, 0, 400, 300).s, MAX_ZOOM);
	});
	it('keeps the photo over the frame when it pans', () => {
		const z = { s: 2, x: -100, y: -50 };
		assert.deepEqual(panBy(z, 500, 500, 400, 300), { s: 2, x: 0, y: 0 });
		assert.deepEqual(panBy(z, -900, -900, 400, 300), { s: 2, x: -400, y: -300 });
		assert.deepEqual(clampPan({ s: 1, x: 30, y: 30 }, 400, 300), NO_ZOOM);
	});
	it('toggles 2x at the point with a double tap', () => {
		const z = toggleAt(NO_ZOOM, 200, 150, 400, 300);
		assert.deepEqual(z, { s: 2, x: -200, y: -150 });
		assert.deepEqual(toggleAt(z, 10, 10, 400, 300), NO_ZOOM);
	});
	it('zooms in for a pinch out on a trackpad', () => {
		assert.ok(wheelFactor(-10) > 1);
		assert.ok(wheelFactor(10) < 1);
	});
});

describe('previewRatio', () => {
	it('uses the photo ratio in the range 4:3 to 16:9', () => {
		assert.equal(previewRatio(1500, 1000), 1.5);
		assert.equal(previewRatio(1000, 1000), 4 / 3);
		assert.equal(previewRatio(3000, 1000), 16 / 9);
	});
	it('gives 16:10 with no size', () => {
		assert.equal(previewRatio(0, 0), 1.6);
	});
	it('sizes the preview box to the ratio', () => {
		const area = { left: 900, top: 300, right: 1200, bottom: 450 };
		assert.equal(previewPlace({ left: 900, top: 600, right: 984, bottom: 656 }, area, 1280, 800, 16, 1.5).height, 200);
	});
});
