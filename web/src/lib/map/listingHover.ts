// Hover preview of the map listing pins (owner, 2026-11-18). MapView.svelte shows ../listing/PeekCard.svelte.
// - The card shows HOVER_MS after the pointer stops on one price pill or dot. A sweep across the map shows no card.
// - The card hides on pointer leave, on a map move and on a click.
// - A touch screen shows no card. A mouse event soon after a touch is a touch event in disguise.
// The class has no map and no page state, so that a unit test can run it with fake timers.
// Each map layer with a click card has a hover card too (./peeks.ts). The listing card is one of them.
import type { Peek } from './peeks';

/** The wait before the card shows, in ms. */
export const HOVER_MS = 150;
/** A mouse event in this time after a touch comes from the touch, in ms. */
export const TOUCH_GRACE_MS = 800;

export interface PeekData {
	id: number | string;
	/** The pointer position in window px. */
	x: number;
	y: number;
	price: string;
	address: string;
	facts: string;
}

export interface Timers {
	set: (fn: () => void, ms: number) => unknown;
	clear: (handle: unknown) => void;
	now: () => number;
}

const REAL_TIMERS: Timers = {
	set: (fn, ms) => setTimeout(fn, ms),
	clear: (h) => clearTimeout(h as ReturnType<typeof setTimeout>),
	now: () => Date.now()
};

/** The card data of a map feature (./peeks.ts). id is the key of the feature. */
export interface MapPeek extends Peek {
	id: string;
	/** The pointer position in window px. */
	x: number;
	y: number;
}

/** The fields that the delay reads: the key of the hovered item. */
export interface HoverItem {
	id: number | string;
}

/** The show delay and the touch rule of the hover card. `show` gets the card data, or null to hide the card. */
export class HoverDelay<T extends HoverItem = PeekData> {
	private key: number | string | null = null;
	private pending: T | null = null;
	private shown = false;
	private timer: unknown = null;
	private touchAt = -Infinity;
	private readonly show: (data: T | null) => void;
	private readonly ms: number;
	private readonly timers: Timers;

	constructor(show: (data: T | null) => void, ms = HOVER_MS, timers: Timers = REAL_TIMERS) {
		this.show = show;
		this.ms = ms;
		this.timers = timers;
	}

	/** Record a touch. The mouse events that follow it show no card. */
	touch(): void {
		this.touchAt = this.timers.now();
		this.hide();
	}

	/** The pointer is over one listing. The card follows the pointer on the same listing. */
	move(data: T): void {
		if (this.timers.now() - this.touchAt < TOUCH_GRACE_MS) return;
		if (data.id === this.key) {
			this.pending = data;
			if (this.shown) this.show(data);
			return;
		}
		this.hide();
		this.key = data.id;
		this.pending = data;
		this.timer = this.timers.set(() => {
			this.timer = null;
			if (!this.pending) return;
			this.shown = true;
			this.show(this.pending);
		}, this.ms);
	}

	/** The pointer left the listing, the map moved or the person clicked. */
	hide(): void {
		if (this.timer !== null) this.timers.clear(this.timer);
		this.timer = null;
		this.key = null;
		this.pending = null;
		if (this.shown) {
			this.shown = false;
			this.show(null);
		}
	}
}
