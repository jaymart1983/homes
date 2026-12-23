// "Drive with me" on the map (MOB-01). Owner, 2026-11-19: the "Locate me" button of the map controls it.
// - A long press (or a right-click) on Locate starts Drive. A tap on Locate (Stop icon) stops it.
// - A map move of the person pauses Drive. A tap on Locate continues it.
// - After PAUSE_LIMIT_MS of pause, Drive stops by itself.
// The map page shows the Drive overlay while Drive is on or paused. The overlay keeps the GPS watch.

/** off: no Drive. on: the map follows the car and shows the side listings. paused: a normal map with the location dot. */
export type DriveState = 'off' | 'on' | 'paused';

/** A pause of this length or more stops Drive (1 hour). */
export const PAUSE_LIMIT_MS = 60 * 60 * 1000;

let state = $state<DriveState>('off');
let pausedAt = 0;

export const driveMode = {
	get state(): DriveState {
		return state;
	},
	/** True while Drive is on or paused. */
	get on(): boolean {
		return state !== 'off';
	},
	/** True while the map follows the car. */
	get following(): boolean {
		return state === 'on';
	},
	start(): void {
		state = 'on';
	},
	stop(): void {
		state = 'off';
	},
	pause(now = Date.now()): void {
		if (state !== 'on') return;
		state = 'paused';
		pausedAt = now;
	},
	resume(): void {
		if (state === 'paused') state = 'on';
	},
	/** Stop Drive when the pause is PAUSE_LIMIT_MS or more. Return true when Drive stopped. */
	expire(now = Date.now()): boolean {
		if (state !== 'paused' || now - pausedAt < PAUSE_LIMIT_MS) return false;
		state = 'off';
		return true;
	}
};
