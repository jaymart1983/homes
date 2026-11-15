// Entry point of the background drive mode for the foreground drive mode (MOB-01).
// Use:
// 1. At the Drive button, call createBackgroundDrive(). A null result means that the mode is off.
// 2. Call controller.start(shownIds, position) in the same tap handler.
// 3. At the Stop button, call controller.stop().
import { nativeDrive } from './bridge';
import { BackgroundDriveController } from './controller';
import { backgroundDriveWanted, getLiveActivityPref } from './switch';
import type { ListingFeature } from './types';

export { BackgroundDriveController } from './controller';
export type { DriveActivityState, DrivePosition, ListingFeature, NearbyListing } from './types';

export function createBackgroundDrive(
	listings: () => readonly ListingFeature[],
	onError: (message: string) => void = (m) => console.warn(m)
): BackgroundDriveController | null {
	if (!backgroundDriveWanted()) return null;
	const native = nativeDrive();
	if (!native) return null;
	return new BackgroundDriveController({
		native,
		listings,
		isVisible: () => typeof document === 'undefined' || document.visibilityState === 'visible',
		liveActivity: getLiveActivityPref(),
		onError
	});
}
