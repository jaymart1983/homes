// Helpers of the Backups card (DB-BACKUP). Each function returns plain text. No function returns HTML.

export interface BackupSettings {
	enabled: boolean;
	time: string;
	keep_daily: number;
	keep_weekly: number;
	keep_monthly: number;
}

export interface BackupRun {
	id: number;
	started_at: string | null;
	finished_at: string | null;
	result: 'ok' | 'error' | 'running';
	size_bytes: number | null;
	error: string | null;
}

export interface Limit {
	min: number;
	max: number;
}

export interface BackupStatus {
	settings: BackupSettings;
	timezone: string;
	limits: Record<'keep_daily' | 'keep_weekly' | 'keep_monthly', Limit>;
	next_run_at: string | null;
	job: 'waiting' | 'running' | null;
	runs: BackupRun[];
	queued?: 'queued' | 'already';
	changed?: string[];
}

const UNITS = ['B', 'KB', 'MB', 'GB', 'TB'];

/** Size in bytes as short text, for example "12.3 MB". Null gives an empty text. */
export function sizeText(bytes: number | null | undefined): string {
	if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes < 0) return '';
	let v = bytes;
	let i = 0;
	while (v >= 1000 && i < UNITS.length - 1) {
		v /= 1000;
		i += 1;
	}
	return i === 0 ? `${v} B` : `${v < 10 ? v.toFixed(1) : Math.round(v)} ${UNITS[i]}`;
}

/** Label of a run result. */
export function resultText(run: Pick<BackupRun, 'result'>): string {
	return run.result === 'ok' ? 'OK' : run.result === 'error' ? 'Failed' : 'Running';
}

/** True for a 24-hour time "HH:MM". */
export function validTime(v: string): boolean {
	return /^([01]\d|2[0-3]):[0-5]\d$/.test(v);
}

/** True when each value is valid. The server checks the same rules. */
export function validSettings(s: BackupSettings, limits: BackupStatus['limits']): boolean {
	if (!validTime(s.time)) return false;
	return (['keep_daily', 'keep_weekly', 'keep_monthly'] as const).every(
		(k) => Number.isInteger(s[k]) && s[k] >= limits[k].min && s[k] <= limits[k].max
	);
}

/** Date and time as short text in the given time zone, for example "Nov 16, 3:30 AM". */
export function whenText(v: string | null | undefined, timeZone?: string): string {
	if (!v) return '';
	const d = new Date(v);
	if (Number.isNaN(d.getTime())) return v;
	return d.toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZone });
}
