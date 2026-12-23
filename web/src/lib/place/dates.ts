// Date window of the event layer and the time text of an event (work package UI-02).
// Utah and the Boise area both use the America/Denver time zone. Each date is a "YYYY-MM-DD" text of that day.

export const EVENT_TZ = 'America/Denver';
export const MAX_WINDOW_DAYS = 366;

export type WindowPreset = 'today' | 'weekend' | 'week' | 'month' | 'custom';

export interface EventWindow {
	preset: WindowPreset;
	from: string;
	to: string;
}

export const PRESETS: { key: WindowPreset; label: string }[] = [
	{ key: 'today', label: 'Today' },
	{ key: 'weekend', label: 'This weekend' },
	{ key: 'week', label: 'Next 7 days' },
	{ key: 'month', label: 'Next 30 days' },
	{ key: 'custom', label: 'Dates' }
];

const DAY_RE = /^\d{4}-\d{2}-\d{2}$/;

export function isDay(v: unknown): v is string {
	if (typeof v !== 'string' || !DAY_RE.test(v)) return false;
	const d = new Date(`${v}T00:00:00Z`);
	return !Number.isNaN(d.getTime()) && d.toISOString().slice(0, 10) === v;
}

/** Return the day of a time in the time zone, as YYYY-MM-DD. */
export function dayIn(at: Date, tz: string = EVENT_TZ): string {
	// The en-CA format gives YYYY-MM-DD.
	return new Intl.DateTimeFormat('en-CA', { timeZone: tz, year: 'numeric', month: '2-digit', day: '2-digit' }).format(at);
}

export function addDays(day: string, n: number): string {
	const d = new Date(`${day}T00:00:00Z`);
	d.setUTCDate(d.getUTCDate() + n);
	return d.toISOString().slice(0, 10);
}

/** 0 = Sunday, 6 = Saturday. */
export function weekday(day: string): number {
	return new Date(`${day}T00:00:00Z`).getUTCDay();
}

export function daysBetween(from: string, to: string): number {
	return Math.round((Date.parse(`${to}T00:00:00Z`) - Date.parse(`${from}T00:00:00Z`)) / 86_400_000);
}

/** Return the window of a preset. "This weekend" is Saturday and Sunday. On a Sunday it is that day only. */
export function presetWindow(preset: WindowPreset, today: string, custom?: { from: string; to: string }): EventWindow {
	switch (preset) {
		case 'today':
			return { preset, from: today, to: today };
		case 'weekend': {
			const w = weekday(today);
			if (w === 0) return { preset, from: today, to: today };
			const sat = addDays(today, 6 - w);
			return { preset, from: sat, to: addDays(sat, 1) };
		}
		case 'week':
			return { preset, from: today, to: addDays(today, 6) };
		case 'month':
			return { preset, from: today, to: addDays(today, 29) };
		case 'custom':
			return checkCustom(custom?.from ?? today, custom?.to ?? addDays(today, 29));
	}
}

/** Make a custom window valid: the end is on or after the start, and the window has 366 days or fewer. */
export function checkCustom(from: string, to: string): EventWindow {
	const f = isDay(from) ? from : dayIn(new Date());
	let t = isDay(to) ? to : f;
	if (daysBetween(f, t) < 0) t = f;
	if (daysBetween(f, t) + 1 > MAX_WINDOW_DAYS) t = addDays(f, MAX_WINDOW_DAYS - 1);
	return { preset: 'custom', from: f, to: t };
}

export function windowQuery(w: EventWindow): string {
	return `from=${encodeURIComponent(w.from)}&to=${encodeURIComponent(w.to)}`;
}

function shortDay(day: string): string {
	return new Date(`${day}T12:00:00Z`).toLocaleDateString('en-US', { timeZone: 'UTC', month: 'short', day: 'numeric' });
}

export function windowLabel(w: EventWindow): string {
	return w.from === w.to ? shortDay(w.from) : `${shortDay(w.from)} to ${shortDay(w.to)}`;
}

/** Text of an event time in its own time zone. An all-day event shows the date only. */
export function eventTime(startsAt: unknown, opts: { allDay?: boolean; tz?: string; endsAt?: unknown } = {}): string {
	if (typeof startsAt !== 'string') return 'Time unknown';
	const start = new Date(startsAt);
	if (Number.isNaN(start.getTime())) return 'Time unknown';
	const tz = opts.tz || EVENT_TZ;
	const dateOpts: Intl.DateTimeFormatOptions = { timeZone: tz, weekday: 'short', month: 'short', day: 'numeric' };
	if (opts.allDay) {
		const end = typeof opts.endsAt === 'string' ? new Date(opts.endsAt) : null;
		const first = start.toLocaleDateString('en-US', dateOpts);
		if (end && !Number.isNaN(end.getTime()) && dayIn(end, tz) !== dayIn(start, tz)) {
			return `${first} to ${end.toLocaleDateString('en-US', dateOpts)}`;
		}
		return first;
	}
	return start.toLocaleString('en-US', { ...dateOpts, hour: 'numeric', minute: '2-digit' });
}
