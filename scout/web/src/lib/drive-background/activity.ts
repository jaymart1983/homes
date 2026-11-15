// Content of the iPhone Live Activity. iOS 26 and later show the Live Activity in CarPlay Dashboard.
// Apple limits the static and dynamic data of a Live Activity to 4 KB together.
// This module keeps the content state well below 1 KB.
import { distanceText, factsText, priceShort } from './rules';
import type { DriveActivityItem, DriveActivityState, NearbyListing } from './types';

/** Maximum number of items in the Live Activity. CarPlay shows only the first item. */
export const ACTIVITY_ITEMS = 3;

/** Upper limit for the JSON size of one content state, in bytes. Apple gives 4 KB for all data. */
export const ACTIVITY_STATE_MAX_BYTES = 1024;

const FIELD_MAX = 24;

function clip(s: string): string {
	return s.length > FIELD_MAX ? s.slice(0, FIELD_MAX) : s;
}

function markText(n: NearbyListing): string {
	if (n.mark === 'new') return 'new';
	if (n.mark === 'price_change') return 'price';
	return '';
}

/** Make the Live Activity content state from the nearest list. */
export function buildActivityState(
	nearby: readonly NearbyListing[],
	alertRadiusM: number,
	nowMs: number
): DriveActivityState {
	const items: DriveActivityItem[] = nearby.slice(0, ACTIVITY_ITEMS).map((n) => ({
		id: n.id,
		price: clip(priceShort(n.price)),
		facts: clip(factsText(n)),
		distance: clip(distanceText(n.distanceM)),
		mark: markText(n)
	}));
	return {
		updatedAt: Math.floor(nowMs / 1000),
		nearbyCount: nearby.filter((n) => n.distanceM <= alertRadiusM).length,
		items
	};
}

/** Return the JSON size of a content state in bytes. */
export function stateBytes(state: DriveActivityState): number {
	return new TextEncoder().encode(JSON.stringify(state)).length;
}

/**
 * Decide when to send a Live Activity update. iOS limits the update rate, so the mode sends few updates.
 * Rules:
 * 1. Send the first state at once.
 * 2. Do not send a state with the same items and count as the last sent state.
 * 3. Send a changed state only when minIntervalMs passed since the last sent state.
 */
export class ActivityThrottle {
	private readonly minIntervalMs: number;
	private lastKey: string | null = null;
	private lastSentMs: number | null = null;

	constructor(minIntervalMs: number) {
		this.minIntervalMs = minIntervalMs;
	}

	shouldSend(state: DriveActivityState, nowMs: number): boolean {
		const key = JSON.stringify([state.nearbyCount, state.items]);
		if (key === this.lastKey) return false;
		if (this.lastSentMs !== null && nowMs - this.lastSentMs < this.minIntervalMs) return false;
		this.lastKey = key;
		this.lastSentMs = nowMs;
		return true;
	}

	reset(): void {
		this.lastKey = null;
		this.lastSentMs = null;
	}
}
