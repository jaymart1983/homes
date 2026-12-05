// "Drive with me" layout (owner, 2026-11-18). No Svelte import. The unit tests load this module as plain TypeScript.
// - From DRIVE_WIDE_MIN px: a listing column at the left quarter and at the right quarter. The map is the middle half.
// - Narrower: the map on top. Under it, the left-side strip in the left half and the right-side strip in the right half.
// - The car shows at LOOK_AHEAD of the free map height from its top, so the map shows more of the road ahead.
import type { Insets } from '../map/camera';

/** From this window width the columns are at the sides. Narrower: the strips under the map. */
export const DRIVE_WIDE_MIN = 700;
/** The share of the window width of each side column. */
export const COLUMN_SHARE = 0.25;
/** The position of the car in the free map height, from the top. */
export const LOOK_AHEAD = 0.625;
/** The height of the top bar of the map page. */
export const DRIVE_BAR = 60;
/** The smallest free map height. */
const MIN_FREE = 120;

/** The data that the map needs for the drive mode (MapView, ./mapDrive.ts). */
export interface DriveView {
	pos: [number, number];
	/** Accuracy radius in meters, or null. */
	accuracy: number | null;
	/** The direction of travel in degrees. Null: the marker shows a dot only. */
	heading: number | null;
	/** The map bearing in degrees: the heading (heading-up). */
	bearing: number;
	/** True: the camera follows the car. False: Drive is paused. The marker moves and the camera stays. */
	follow: boolean;
	/** The listings of the two columns. The map marks each one with its side. */
	sides: { id: number; lon: number; lat: number; side: 'left' | 'right' }[];
}

export function driveWide(width: number): boolean {
	return width >= DRIVE_WIDE_MIN;
}

/**
 * The map padding of the drive mode. dock: the height of the drive part at the bottom (the strips on a phone,
 * 0 on a wide screen). The car is at the middle of the free width and at LOOK_AHEAD
 * of the free height between the top bar and the dock.
 */
export function driveInsets(width: number, height: number, dock: number, bar = DRIVE_BAR): Insets {
	const side = driveWide(width) ? Math.round(width * COLUMN_SHARE) : 0;
	const bottom = Math.max(0, Math.min(Math.round(dock), height - bar - MIN_FREE));
	const free = height - bottom - bar;
	// The padding center is at (top + height - bottom) / 2. Solve for the car at bar + LOOK_AHEAD * free.
	const top = Math.round(bar + (2 * LOOK_AHEAD - 1) * free);
	return { left: side, right: side, top, bottom };
}
