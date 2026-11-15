// Resume and restart rules for the phone shell (MOB-02 acceptance: "After an app resume, the session and the view stay").
//
// - A normal resume keeps the web view. The page, the session cookie and the view stay. The shell only sends
//   the window event "scout:resume" with the time in the background, so that the map can check its state.
// - iOS can stop the app in the background. The next start loads the root path. The shell then opens the last
//   view again, if the person used it in the last RESTORE_MAX_AGE_MS and no link opened the app.
// - The session cookie is persistent (Max-Age, scout/scout/auth/sessions.py). It stays after a restart.
import { safeAppPath } from './links.ts';
import type { KeyValueStore } from './push.ts';

export const LAST_PATH_KEY = 'scout.shell.lastPath';
export const STARTED_KEY = 'scout.shell.started';
export const RESUME_EVENT = 'scout:resume';
/** The shell opens the last view again only if the person used it in this time. */
export const RESTORE_MAX_AGE_MS = 12 * 60 * 60 * 1000;

interface StoredPath {
	path: string;
	at: number;
}

export function recordPath(storage: KeyValueStore, path: string, now: number): void {
	const safe = safeAppPath(path);
	if (!safe) return;
	try {
		storage.setItem(LAST_PATH_KEY, JSON.stringify({ path: safe, at: now } satisfies StoredPath));
	} catch {
		// Storage can be full or blocked. The next start then opens the root path.
	}
}

/** Return the path to open at a new start, or null. */
export function pathToRestore(storage: KeyValueStore, currentPath: string, now: number): string | null {
	// Only a start at the root path restores. A reload of a view keeps that view.
	if (currentPath !== '/' && currentPath !== '') return null;
	let stored: Partial<StoredPath>;
	try {
		const raw = storage.getItem(LAST_PATH_KEY);
		if (!raw) return null;
		stored = JSON.parse(raw) as Partial<StoredPath>;
	} catch {
		return null;
	}
	if (typeof stored.at !== 'number' || now - stored.at > RESTORE_MAX_AGE_MS || now < stored.at) return null;
	const path = safeAppPath(stored.path);
	if (!path || path === '/') return null;
	return path;
}

/**
 * True only at the first page load after the app started. The session storage of the web view is empty after
 * a new start of the app. A reload of the page (for example after the web content process stops) keeps it.
 */
export function isColdStart(session: KeyValueStore): boolean {
	try {
		if (session.getItem(STARTED_KEY)) return false;
		session.setItem(STARTED_KEY, '1');
		return true;
	} catch {
		return false;
	}
}

/** Measure the time in the background between "pause" and "resume". */
export class BackgroundClock {
	private pausedAt: number | null = null;

	pause(now: number): void {
		this.pausedAt = now;
	}

	/** Return the time in the background in milliseconds. Return 0 if no pause came first. */
	resume(now: number): number {
		const ms = this.pausedAt === null ? 0 : Math.max(0, now - this.pausedAt);
		this.pausedAt = null;
		return ms;
	}
}
