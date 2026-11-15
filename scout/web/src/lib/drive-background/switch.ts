// Switches of the background drive mode. Each switch is off by default.
// The mode is available only when all of these conditions are true:
// 1. Build switch: the web build ran with VITE_SCOUT_DRIVE_BACKGROUND=1. The owner sets it after an owner yes.
// 2. Native switch: the iPhone shell has ScoutDriveBackgroundEnabled = true in Info.plist and has the plugin.
// 3. Person switch: the person turned the mode on in Settings on this phone.
// Browser storage can fail (private mode, blocked storage). Each read and write is in try/catch.
import { nativeDrive } from './bridge';

const KEYS = { background: 'scout.driveBackground', liveActivity: 'scout.driveLiveActivity' } as const;

/** Read the build switch. Each value other than "1" keeps the mode off. */
export function buildSwitchOn(env: Record<string, unknown> | undefined = import.meta.env): boolean {
	return env?.VITE_SCOUT_DRIVE_BACKGROUND === '1';
}

function read(key: string): boolean {
	try {
		return localStorage.getItem(key) === '1';
	} catch {
		return false;
	}
}

function write(key: string, on: boolean): void {
	try {
		if (on) localStorage.setItem(key, '1');
		else localStorage.removeItem(key);
	} catch {
		// The choice applies to this page view only.
	}
}

export function getBackgroundPref(): boolean {
	return read(KEYS.background);
}

export function setBackgroundPref(on: boolean): void {
	write(KEYS.background, on);
}

export function getLiveActivityPref(): boolean {
	return read(KEYS.liveActivity);
}

export function setLiveActivityPref(on: boolean): void {
	write(KEYS.liveActivity, on);
}

/** True when the build switch is on and the page runs in the iPhone shell with the plugin. */
export function backgroundDriveAvailable(): boolean {
	return buildSwitchOn() && nativeDrive() !== null;
}

/** True when the drive mode must start the background session. MOB-01 calls this at the Drive button. */
export function backgroundDriveWanted(): boolean {
	return backgroundDriveAvailable() && getBackgroundPref();
}
