// Alert rules of the background drive mode. The values marked "estimate" need a test drive (owner runbook).
// The Swift fallback (scout/mobile/optional/drive-live-activity/ScoutDriveRules.swift) uses the same values.
import type { DriveMark, DriveNotice, NearbyListing } from './types';

export interface DriveRules {
	/** Number of listings in the nearest list. PLAN.md section 10 item 2 gives 4. */
	nearestLimit: number;
	/** Search radius of the nearest list in meters (estimate). */
	searchRadiusM: number;
	/** A listing inside this radius can make an alert (estimate). */
	alertRadiusM: number;
	/** Minimum time between two alerts. The Android Auto design gives 60 seconds (estimate). */
	alertMinIntervalMs: number;
	/** Maximum number of alerts in one drive session (estimate). */
	maxAlertsPerSession: number;
	/** Ignore a position with a worse horizontal accuracy (estimate). */
	maxAccuracyM: number;
	/** A listing with a list date in this number of days gets the mark "new" (estimate). */
	newDays: number;
	/** "marked": alert only for a listing with a mark. "any": alert for each eligible listing. */
	alertOn: 'marked' | 'any';
	/** Minimum time between two Live Activity updates (estimate). */
	activityMinIntervalMs: number;
	/** Ignore a position that is older than this time. Its distances are old (estimate). */
	maxPositionAgeMs: number;
}

export const DEFAULT_RULES: Readonly<DriveRules> = Object.freeze({
	nearestLimit: 4,
	searchRadiusM: 5_000,
	alertRadiusM: 800,
	alertMinIntervalMs: 60_000,
	maxAlertsPerSession: 30,
	maxAccuracyM: 200,
	newDays: 7,
	alertOn: 'marked',
	activityMinIntervalMs: 15_000,
	maxPositionAgeMs: 30_000
});

/** Statuses that the drive mode shows. A sold or off-market listing is not of interest on a drive. */
const DRIVE_STATUSES = new Set(['active', 'unknown']);

/**
 * Default rule for an eligible listing. The map filters of MOB-01 can replace it.
 * A listing is eligible when all of these conditions are true:
 * 1. in_band is not false.
 * 2. is_builder_plan is not true.
 * 3. The status is active or unknown. A row with no status is eligible.
 */
export function defaultEligible(props: Record<string, unknown>): boolean {
	if (props.in_band === false) return false;
	if (props.is_builder_plan === true) return false;
	const status = props.status;
	return status === undefined || status === null || (typeof status === 'string' && DRIVE_STATUSES.has(status));
}

const DAY_MS = 86_400_000;

/**
 * Return the mark of a listing.
 * 1. A server mark in drive_mark ("new" or "price_change") has priority. MOB-01 or L-packages can add it.
 * 2. Otherwise a list_date in the last newDays days gives "new".
 * 3. Otherwise the listing has no mark.
 */
export function markOf(props: Record<string, unknown>, nowMs: number, newDays = DEFAULT_RULES.newDays): DriveMark {
	const server = props.drive_mark;
	if (server === 'new' || server === 'price_change') return server;
	const listed = props.list_date;
	if (typeof listed === 'string' && /^\d{4}-\d{2}-\d{2}/.test(listed)) {
		const t = Date.parse(listed.length === 10 ? `${listed}T00:00:00Z` : listed);
		if (Number.isFinite(t) && t <= nowMs && nowMs - t <= newDays * DAY_MS) return 'new';
	}
	return null;
}

/**
 * Decide which nearby listing gets a local notification.
 * Rules:
 * 1. A listing gets one alert or less in one drive session.
 * 2. Only a listing inside alertRadiusM can get an alert.
 * 3. With alertOn "marked", only a listing with a mark can get an alert.
 * 4. Two alerts have alertMinIntervalMs or more between them.
 *    A listing that the interval stops stays a candidate for the next position.
 * 5. A session has maxAlertsPerSession alerts or fewer.
 * 6. A marked listing comes before an unmarked listing. Then the nearest listing comes first.
 */
export class AlertGate {
	private readonly rules: DriveRules;
	private readonly seen = new Set<number>();
	private lastAlertMs: number | null = null;
	private sent = 0;

	constructor(rules: DriveRules) {
		this.rules = rules;
	}

	/** Mark listings as seen with no alert. Use this for the cards that were on the screen at the start. */
	markSeen(ids: Iterable<number>): void {
		for (const id of ids) this.seen.add(id);
	}

	get alertCount(): number {
		return this.sent;
	}

	consider(nearby: readonly NearbyListing[], nowMs: number): NearbyListing | null {
		const r = this.rules;
		if (this.sent >= r.maxAlertsPerSession) return null;
		const candidates = nearby.filter(
			(n) => n.distanceM <= r.alertRadiusM && !this.seen.has(n.id) && (r.alertOn === 'any' || n.mark !== null)
		);
		if (candidates.length === 0) return null;
		if (this.lastAlertMs !== null && nowMs - this.lastAlertMs < r.alertMinIntervalMs) return null;
		candidates.sort((a, b) => Number(b.mark !== null) - Number(a.mark !== null) || a.distanceM - b.distanceM || a.id - b.id);
		const pick = candidates[0];
		this.seen.add(pick.id);
		this.lastAlertMs = nowMs;
		this.sent += 1;
		return pick;
	}
}

const usd = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 });

const METERS_PER_MILE = 1609.344;
const FEET_PER_METER = 3.28084;

/** Distance text in US units: feet under 0.1 mile, then miles with one decimal. */
export function distanceText(m: number): string {
	if (!Number.isFinite(m) || m < 0) return '';
	const miles = m / METERS_PER_MILE;
	if (miles < 0.1) return `${Math.max(50, Math.round((m * FEET_PER_METER) / 50) * 50)} ft`;
	if (miles < 10) return `${miles.toFixed(1)} mi`;
	return `${Math.round(miles)} mi`;
}

/** Short price text: "$625k", "$1.25M". Null gives "Price unknown". */
export function priceShort(v: number | null): string {
	if (v === null || !Number.isFinite(v) || v <= 0) return 'Price unknown';
	if (v >= 1_000_000) return `$${(v / 1_000_000).toFixed(2).replace(/\.?0+$/, '')}M`;
	if (v >= 1_000) return `$${Math.round(v / 1_000)}k`;
	return usd.format(v);
}

/** Short facts text: "3 bd 2 ba 1,850 sqft". Each unknown value is omitted. */
export function factsText(n: Pick<NearbyListing, 'beds' | 'baths' | 'sqft'>, withSqft = false): string {
	const parts: string[] = [];
	if (n.beds !== null) parts.push(`${n.beds} bd`);
	if (n.baths !== null) parts.push(`${n.baths} ba`);
	if (withSqft && n.sqft !== null) parts.push(`${Math.round(n.sqft).toLocaleString('en-US')} sqft`);
	return parts.join(' ');
}

/** Notification text for one alert. The text is plain text. A screen reader or a car speaker can read it. */
export function noticeFor(n: NearbyListing): DriveNotice {
	const label = n.mark === 'new' ? 'New listing' : n.mark === 'price_change' ? 'Price change' : 'Listing';
	const title = `${label} ${distanceText(n.distanceM)} away`;
	const price = n.price === null ? 'Price unknown' : usd.format(n.price);
	const facts = factsText(n, true);
	const where = [n.address, n.city].filter((v): v is string => v !== null).join(', ');
	const body = [price, facts, where].filter((v) => v !== '').join('. ');
	return { listingId: n.id, title, body: body.slice(0, 180), path: `/l/${n.id}` };
}
