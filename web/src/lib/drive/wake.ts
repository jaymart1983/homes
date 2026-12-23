// Screen wake lock for "Drive with me" (MOB-01). The screen stays on while the mode runs.
// The browser releases the lock when the page goes to the background. The class asks again when the page
// is visible again. iPhone: the lock works in the Home Screen app on iOS 18.4 or later.

export type WakeState = 'on' | 'off' | 'unsupported' | 'refused';

export class ScreenWake {
	state: WakeState = 'off';
	private sentinel: WakeLockSentinel | null = null;
	private active = false;
	private readonly onChange: (s: WakeState) => void;
	private readonly onVisible = () => {
		if (this.active && document.visibilityState === 'visible' && !this.sentinel) void this.request();
	};

	constructor(onChange: (s: WakeState) => void = () => {}) {
		this.onChange = onChange;
	}

	private set(s: WakeState): void {
		this.state = s;
		this.onChange(s);
	}

	private async request(): Promise<void> {
		if (!('wakeLock' in navigator) || !navigator.wakeLock) {
			this.set('unsupported');
			return;
		}
		try {
			const lock = await navigator.wakeLock.request('screen');
			if (!this.active) {
				await lock.release();
				return;
			}
			this.sentinel = lock;
			lock.addEventListener('release', () => {
				if (this.sentinel === lock) this.sentinel = null;
				if (this.active) this.set('off');
			});
			this.set('on');
		} catch {
			this.set('refused');
		}
	}

	async acquire(): Promise<void> {
		if (this.active) return;
		this.active = true;
		document.addEventListener('visibilitychange', this.onVisible);
		await this.request();
	}

	async release(): Promise<void> {
		this.active = false;
		document.removeEventListener('visibilitychange', this.onVisible);
		const lock = this.sentinel;
		this.sentinel = null;
		try {
			await lock?.release();
		} catch {
			// The lock can be gone already.
		}
		this.set('off');
	}
}
