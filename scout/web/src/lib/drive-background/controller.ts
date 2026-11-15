// Controller of the background drive mode (web part).
// The native location session sends positions to this controller while the web view runs.
// For each position the controller does these steps in the browser:
// 1. Find the nearest eligible listings in the loaded GeoJSON. It sends no server request.
// 2. Ask the AlertGate for one new nearby listing, and send a local notification for it.
// 3. Update the Live Activity when the content changed and the throttle permits it.
// iOS can suspend the web view in the background. Then the Swift fallback in ScoutDrivePlugin.swift takes the work.
import { ActivityThrottle, buildActivityState } from './activity';
import type { ListenerHandle, NativeDrive } from './bridge';
import { nearestListings } from './geo';
import { AlertGate, DEFAULT_RULES, defaultEligible, markOf, noticeFor, type DriveRules } from './rules';
import type { DriveActivityState, DrivePosition, ListingFeature, NearbyListing } from './types';

export interface ControllerDeps {
	native: NativeDrive;
	/** Return the listing features that the map has now. */
	listings: () => readonly ListingFeature[];
	/** Return true when the page is visible. The foreground drive mode (MOB-01) then shows the cards. */
	isVisible: () => boolean;
	now?: () => number;
	rules?: Partial<DriveRules>;
	/** Replace the default eligibility rule with the map filters. */
	eligible?: (props: Record<string, unknown>) => boolean;
	liveActivity: boolean;
	/** Receive a short text for each error. The controller never throws into the native callback. */
	onError?: (message: string) => void;
}

export type ControllerState = 'stopped' | 'starting' | 'running' | 'stopping';

export class BackgroundDriveController {
	private readonly deps: ControllerDeps;
	private readonly rules: DriveRules;
	private readonly now: () => number;
	private gate: AlertGate;
	private throttle: ActivityThrottle;
	private listener: ListenerHandle | null = null;
	private queue: Promise<void> = Promise.resolve();
	private stateValue: ControllerState = 'stopped';
	private nearbyValue: NearbyListing[] = [];

	constructor(deps: ControllerDeps) {
		this.deps = deps;
		this.rules = { ...DEFAULT_RULES, ...deps.rules };
		this.now = deps.now ?? Date.now;
		this.gate = new AlertGate(this.rules);
		this.throttle = new ActivityThrottle(this.rules.activityMinIntervalMs);
	}

	get state(): ControllerState {
		return this.stateValue;
	}

	/** The nearest listings of the last accepted position. */
	get nearby(): readonly NearbyListing[] {
		return this.nearbyValue;
	}

	get alertCount(): number {
		return this.gate.alertCount;
	}

	/**
	 * Start the native location session. Call this only from a tap while the page is visible.
	 * iOS starts a background location session only from the foreground.
	 * @param shownIds The listing IDs on the screen now. They get no alert.
	 * @param start The position of the foreground mode, if one exists.
	 */
	async start(shownIds: Iterable<number> = [], start: DrivePosition | null = null): Promise<void> {
		if (this.stateValue !== 'stopped') return;
		this.stateValue = 'starting';
		this.gate = new AlertGate(this.rules);
		this.gate.markSeen(shownIds);
		this.throttle.reset();
		this.nearbyValue = start ? this.findNearby(start) : [];
		let initialState: DriveActivityState | null = null;
		if (this.deps.liveActivity && start) {
			initialState = buildActivityState(this.nearbyValue, this.rules.alertRadiusM, this.now());
			this.throttle.shouldSend(initialState, this.now());
		}
		try {
			this.listener = await this.deps.native.addListener('position', (p) => this.enqueue(p));
			await this.deps.native.start({
				distanceFilterM: 25,
				liveActivity: this.deps.liveActivity,
				initialState
			});
			this.stateValue = 'running';
		} catch (err) {
			this.report('The background drive mode did not start', err);
			await this.release();
			this.stateValue = 'stopped';
			throw err;
		}
	}

	/** Stop the location session and end the Live Activity. */
	async stop(): Promise<void> {
		if (this.stateValue === 'stopped' || this.stateValue === 'stopping') return;
		this.stateValue = 'stopping';
		await this.queue;
		try {
			await this.deps.native.stop();
		} catch (err) {
			this.report('The location session did not stop', err);
		}
		if (this.deps.liveActivity) {
			try {
				await this.deps.native.endActivity();
			} catch (err) {
				this.report('The Live Activity did not end', err);
			}
		}
		await this.release();
		this.stateValue = 'stopped';
	}

	/** Process one position. The native listener calls this through a queue. Tests call it directly. */
	async handlePosition(p: DrivePosition): Promise<void> {
		if (this.stateValue !== 'running' && this.stateValue !== 'starting') return;
		await this.process(p);
		// The ack tells the native side that the web code runs. It goes also for an ignored position.
		try {
			await this.deps.native.ack({ timestamp: p.timestamp });
		} catch (err) {
			this.report('The position ack failed', err);
		}
	}

	private async process(p: DrivePosition): Promise<void> {
		if (!Number.isFinite(p.lat) || !Number.isFinite(p.lon)) return;
		if (typeof p.accuracy === 'number' && p.accuracy > this.rules.maxAccuracyM) return;
		const nowMs = this.now();
		this.nearbyValue = this.findNearby(p);
		if (!this.deps.isVisible()) {
			const pick = this.gate.consider(this.nearbyValue, nowMs);
			if (pick) {
				try {
					await this.deps.native.notify(noticeFor(pick));
				} catch (err) {
					this.report('The notification was not sent', err);
				}
			}
		}
		if (this.deps.liveActivity) {
			const state = buildActivityState(this.nearbyValue, this.rules.alertRadiusM, nowMs);
			if (this.throttle.shouldSend(state, nowMs)) {
				try {
					await this.deps.native.updateActivity(state);
				} catch (err) {
					this.report('The Live Activity did not update', err);
				}
			}
		}
	}

	/** Resolve when the controller processed each queued position. */
	idle(): Promise<void> {
		return this.queue;
	}

	private enqueue(p: DrivePosition): void {
		this.queue = this.queue.then(() => this.handlePosition(p)).catch((err) => this.report('A position failed', err));
	}

	private findNearby(p: Pick<DrivePosition, 'lat' | 'lon'>): NearbyListing[] {
		const r = this.rules;
		return nearestListings(this.deps.listings(), p, {
			limit: r.nearestLimit,
			maxDistanceM: r.searchRadiusM,
			eligible: this.deps.eligible ?? defaultEligible,
			markOf: (props, nowMs) => markOf(props, nowMs, r.newDays),
			nowMs: this.now()
		});
	}

	private async release(): Promise<void> {
		const l = this.listener;
		this.listener = null;
		if (l) {
			try {
				await l.remove();
			} catch (err) {
				this.report('The position listener did not stop', err);
			}
		}
	}

	private report(what: string, err: unknown): void {
		const detail = err instanceof Error ? err.message : String(err);
		this.deps.onError?.(`${what}: ${detail}`);
	}
}
