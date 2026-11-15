// Bridge to the native plugin "ScoutDrive" of the iPhone shell (MOB-02).
// The Swift code is in scout/mobile/optional/drive-live-activity/ScoutDrivePlugin.swift.
// In a browser or in the PWA, nativeDrive() returns null. Then the background drive mode is not available.
// The web app has no @capacitor/core dependency now. The bridge uses the global object that the shell injects.
import type { DriveActivityState, DriveNotice, DrivePosition } from './types';

/** Name of the native plugin. The Swift class gives the same jsName. */
export const PLUGIN_NAME = 'ScoutDrive';

export interface DriveStartOptions {
	/** Distance filter of the location session in meters. */
	distanceFilterM: number;
	/** Start a Live Activity. iOS 26 and later show it in CarPlay. */
	liveActivity: boolean;
	/** The first Live Activity content. */
	initialState: DriveActivityState | null;
	/** The listing IDs on the screen at the start. The native fallback gate gives them no alert. */
	shownIds: number[];
}

export interface DriveNativeStatus {
	/** Value of the Info.plist key ScoutDriveBackgroundEnabled. False is the default. */
	enabled: boolean;
	/** Location permission: "notDetermined", "denied", "restricted", "whenInUse" or "always". */
	location: string;
	/** True when the person permits Live Activities for the app. */
	activitiesEnabled: boolean;
	/** True when the person permits notifications for the app. */
	notificationsEnabled: boolean;
}

export interface ListenerHandle {
	remove(): Promise<void>;
}

/**
 * Methods of the native plugin. Each method rejects when the native switch is off.
 * The native side holds the one gate state of the session. notify() posts no notice when that gate stops it.
 * Then notify() resolves with no error.
 */
export interface NativeDrive {
	status(): Promise<DriveNativeStatus>;
	start(opts: DriveStartOptions): Promise<void>;
	stop(): Promise<void>;
	notify(notice: DriveNotice): Promise<void>;
	updateActivity(state: DriveActivityState): Promise<void>;
	endActivity(): Promise<void>;
	/**
	 * Tell the native side that the web code processed a position.
	 * When no ack comes for some seconds in the background, the native fallback can do the work.
	 */
	ack(p: { timestamp: number }): Promise<void>;
	/**
	 * Tell the native gate about listings that the person saw on the screen.
	 * The native fallback then gives them no alert.
	 */
	markSeen(p: { ids: number[] }): Promise<void>;
	addListener(event: 'position', fn: (p: DrivePosition) => void): Promise<ListenerHandle>;
}

interface CapacitorGlobal {
	isNativePlatform?: () => boolean;
	getPlatform?: () => string;
	registerPlugin?: (name: string) => unknown;
	Plugins?: Record<string, unknown>;
}

function isNativeDrive(v: unknown): v is NativeDrive {
	if (!v || (typeof v !== 'object' && typeof v !== 'function')) return false;
	const o = v as Record<string, unknown>;
	return ['status', 'start', 'stop', 'notify', 'updateActivity', 'endActivity', 'ack', 'markSeen', 'addListener'].every(
		(k) => typeof o[k] === 'function'
	);
}

let cached: NativeDrive | null | undefined;

/**
 * Return the native plugin, or null.
 * The function returns null in each of these cases:
 * 1. The page does not run in the Capacitor shell.
 * 2. The platform is not iOS. The Android background mode is not designed.
 * 3. The shell does not have the plugin.
 */
export function nativeDrive(root: { Capacitor?: unknown } = globalThis as { Capacitor?: unknown }): NativeDrive | null {
	if (cached !== undefined && root === globalThis) return cached;
	let found: NativeDrive | null = null;
	const cap = root.Capacitor as CapacitorGlobal | undefined;
	if (cap && cap.isNativePlatform?.() === true && cap.getPlatform?.() === 'ios') {
		const fromPlugins = cap.Plugins?.[PLUGIN_NAME];
		if (isNativeDrive(fromPlugins)) found = fromPlugins;
		else if (typeof cap.registerPlugin === 'function') {
			const registered = cap.registerPlugin(PLUGIN_NAME);
			if (isNativeDrive(registered)) found = registered;
		}
	}
	if (root === globalThis) cached = found;
	return found;
}
