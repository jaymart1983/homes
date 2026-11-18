// Unit tests of the photo overlay layout and index rules and of the hover card rules. The tests send no request.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { isPlainClick, overlayKey, overlayLayout, preloadOrder, stripScroll, swipeStep, STACK_BELOW } from '../../src/lib/listing/photoOverlay.ts';
import { peekPosition, PEEK_GAP, PEEK_W } from '../../src/lib/listing/peek.ts';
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

describe('stripScroll', () => {
	it('keeps the scroll when the thumbnail shows fully', () => {
		assert.equal(stripScroll(100, 90, 0, 400), 0);
	});

	it('scrolls right to show a thumbnail past the right edge', () => {
		// The thumbnail ends at 590. The view shows 0 to 400. 590 + 8 - 400 = 198.
		assert.equal(stripScroll(500, 90, 0, 400), 198);
	});

	it('scrolls left to show a thumbnail before the left edge', () => {
		assert.equal(stripScroll(100, 90, 300, 400), 92);
		assert.equal(stripScroll(4, 90, 300, 400), 0);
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
