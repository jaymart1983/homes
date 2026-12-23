// The state of a chat bubble (AiR on the map, AiF in a File window). Owner, 2026-11-18.
// The bubble opens the chat panel. A reply that lands while the panel is closed gives the unread dot.
// The AiR bubble state is shared: the map moves its center for the open panel, and a File closes the panel.
import type { AirState } from './types';

export const IDLE: AirState = { ready: false, busy: false, replies: 0, runLine: '', runCost: 0, spend: '', spendTitle: '' };

export class Bubble {
	open = $state(false);
	state = $state<AirState>(IDLE);
	unread = $state(false);
	/** The reply count that the person saw. -1 before the thread loads. */
	#seen = -1;

	/** Take a new thread state. A reply count above the seen count sets the unread dot. */
	update(s: AirState): void {
		this.state = s;
		if (!s.ready) return;
		if (this.#seen < 0 || this.open || s.replies < this.#seen) {
			this.#seen = s.replies;
			this.unread = false;
		} else if (s.replies > this.#seen) {
			this.unread = true;
		}
	}

	toggle(): void {
		this.set(!this.open);
	}

	set(open: boolean): void {
		this.open = open;
		if (open) {
			this.#seen = this.state.replies;
			this.unread = false;
		}
	}
}

/** The AiR bubble of the map. */
export const airBubble = new Bubble();
