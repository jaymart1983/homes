// TestFlight build age reminder (PLAN.md section 10 item 3: "A day-60 reminder for each build").
//
// A TestFlight build stops 90 days after the upload. The build number holds the build date in the form
// YYYYMMDDNN (scripts/ios-build-number.mjs sets it). The shell compares that date with the current date.
// From day 60 the shell shows a short reminder bar in the app, one time each day: "Build stops on <date>".
// The bar reaches only the person who opens the iPhone app. The instruction for the owner is not in the bar.
// The worker writes a system alert for the owner at day 60 and at day 80 (scout/scout/jobs/build_reminder.py).
// The worker reads the build number from the device label of the push subscription (push.ts).
// Keep REMIND_DAY, URGENT_DAY and EXPIRY_DAY the same as in that module.
import type { KeyValueStore } from './push.ts';

export const REMIND_DAY = 60;
export const URGENT_DAY = 80;
export const EXPIRY_DAY = 90;
export const SHOWN_KEY = 'scout.shell.reminderShownOn';
const DAY_MS = 24 * 60 * 60 * 1000;

export type ReminderLevel = 'none' | 'remind' | 'urgent' | 'expired';

/** Read the build date from a build number in the form YYYYMMDDNN. Return null for another form. */
export function buildDate(build: unknown): Date | null {
	if (typeof build !== 'string') return null;
	const m = /^(\d{4})(\d{2})(\d{2})(\d{2})$/.exec(build.trim());
	if (!m) return null;
	const [y, mo, d] = [Number(m[1]), Number(m[2]), Number(m[3])];
	const date = new Date(Date.UTC(y, mo - 1, d));
	if (date.getUTCFullYear() !== y || date.getUTCMonth() !== mo - 1 || date.getUTCDate() !== d) return null;
	if (y < 2026) return null;
	return date;
}

/** Full days from the build date to now. Return null if the build number has no date. */
export function buildAgeDays(build: unknown, now: number): number | null {
	const date = buildDate(build);
	if (!date) return null;
	return Math.floor((now - date.getTime()) / DAY_MS);
}

export function reminderLevel(ageDays: number | null): ReminderLevel {
	if (ageDays === null || ageDays < REMIND_DAY) return 'none';
	if (ageDays < URGENT_DAY) return 'remind';
	if (ageDays < EXPIRY_DAY) return 'urgent';
	return 'expired';
}

/** The last day on which the build works, as YYYY-MM-DD. */
export function expiryDate(build: unknown): string | null {
	const date = buildDate(build);
	if (!date) return null;
	return new Date(date.getTime() + EXPIRY_DAY * DAY_MS).toISOString().slice(0, 10);
}

/** The text of the reminder bar. It is short. The upload steps are in the system alert and in the runbook. */
export function reminderText(level: ReminderLevel, build: string): string | null {
	const end = expiryDate(build);
	if (!end) return null;
	switch (level) {
		case 'remind':
		case 'urgent':
			return `Build stops on ${end}`;
		case 'expired':
			return `Build stopped on ${end}`;
		default:
			return null;
	}
}

/** True if the shell must show the reminder today. It records the day. */
export function takeReminderSlot(storage: KeyValueStore, now: number): boolean {
	const today = new Date(now).toISOString().slice(0, 10);
	try {
		if (storage.getItem(SHOWN_KEY) === today) return false;
		storage.setItem(SHOWN_KEY, today);
	} catch {
		// Without storage the reminder shows at each start. That is acceptable.
	}
	return true;
}
