// Autosave with a debounce (AIR-PLAN S4). Plain TypeScript, so the web unit tests can run it in Node.
//
// change(value) starts the timer again. When the timer ends, save(value) runs.
// Only one save runs at a time. A change during a save waits and saves after it.
// flush() saves a waiting value at once, for example when the person closes the File.
// The state text: "saved", "pending" (a change waits), "saving" or "error".

export type SaveState = 'saved' | 'pending' | 'saving' | 'error';

export interface Timers {
	set(fn: () => void, ms: number): unknown;
	clear(handle: unknown): void;
}

const realTimers: Timers = {
	set: (fn, ms) => setTimeout(fn, ms),
	clear: (handle) => clearTimeout(handle as ReturnType<typeof setTimeout>)
};

export const AUTOSAVE_MS = 800;

export interface AutosaveOptions<T> {
	save: (value: T) => Promise<void>;
	onState?: (state: SaveState, error?: unknown) => void;
	delay?: number;
	timers?: Timers;
}

export class Autosaver<T> {
	state: SaveState = 'saved';
	private readonly save: (value: T) => Promise<void>;
	private readonly onState?: (state: SaveState, error?: unknown) => void;
	private readonly delay: number;
	private readonly timers: Timers;
	private timer: unknown = null;
	private waiting = false;
	private value: T | undefined;
	private running: Promise<void> | null = null;

	constructor(opts: AutosaveOptions<T>) {
		this.save = opts.save;
		this.onState = opts.onState;
		this.delay = opts.delay ?? AUTOSAVE_MS;
		this.timers = opts.timers ?? realTimers;
	}

	/** Record a new value. The save starts after the delay with no further change. */
	change(value: T): void {
		this.value = value;
		this.waiting = true;
		this.set('pending');
		this.stopTimer();
		this.timer = this.timers.set(() => {
			this.timer = null;
			void this.run();
		}, this.delay);
	}

	/** Drop a waiting value with no save. Use it after the server gave a newer value. */
	cancel(): void {
		this.stopTimer();
		this.waiting = false;
		if (!this.running) this.set('saved');
	}

	/** Save a waiting value now. Resolves when no save runs and no value waits. */
	async flush(): Promise<void> {
		this.stopTimer();
		while (this.running || this.waiting) {
			if (this.running) await this.running;
			else await this.run();
		}
	}

	get busy(): boolean {
		return this.waiting || this.running !== null;
	}

	private stopTimer(): void {
		if (this.timer !== null) {
			this.timers.clear(this.timer);
			this.timer = null;
		}
	}

	private set(state: SaveState, error?: unknown): void {
		this.state = state;
		this.onState?.(state, error);
	}

	private async run(): Promise<void> {
		if (this.running) return; // The running save starts the next one when it ends.
		if (!this.waiting) return;
		const value = this.value as T;
		this.waiting = false;
		this.set('saving');
		this.running = (async () => {
			try {
				await this.save(value);
				if (!this.waiting) this.set('saved');
			} catch (err) {
				// Each value is a full copy. The next change saves the text again.
				this.set('error', err);
			}
		})();
		await this.running;
		this.running = null;
		if (this.waiting && this.timer === null) {
			this.set('pending');
			this.timer = this.timers.set(() => {
				this.timer = null;
				void this.run();
			}, this.delay);
		}
	}
}
