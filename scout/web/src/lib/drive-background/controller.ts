// Controller of the background drive mode (web part).
// The native location session sends positions to this controller while the web view runs.
// For each position the controller does these steps in the browser:
// 1. Find the nearest eligible listings in the loaded GeoJSON. It sends no server request.
// 2. When the page is visible, mark the listings on the screen as seen. They get no alert later.
// 3. When the page is not visible, ask the AlertGate for one new nearby listing, and send a local notification for it.
// 4. Update the Live Activity when the content changed and the throttle permits it.
// The controller ignores a stale position. iOS can queue the events of a suspended web view and send them later.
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
	/**
	 * Return the listing IDs that the foreground cards (MOB-01) show now.
	 * The default is the IDs of the nearest list of the controller.
	 */
	visibleIds?: () => Iterable<number>;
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
	/** True when stop() ran while start() waited for the native side. */
	private stopRequested = false;
	/** The start() that runs now. stop() waits for it. */
	private pendingStart: Promise<void> | null = null;
	/** Listing IDs that the native gate knows as seen. */
	private nativeSeen = new Set<number>();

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
		this.stopRequested = false;
		const run = this.runStart(shownIds, start);
		this.pendingStart = run.then(
			() => undefined,
			() => undefined
		);
		try {
			await run;
		} finally {
			this.pendingStart = null;
		}
	}

	private async runStart(shownIds: Iterable<number>, start: DrivePosition | null): Promise<void> {
		const shown = [...shownIds];
		this.gate = new AlertGate(this.rules);
		this.gate.markSeen(shown);
		this.nativeSeen = new Set(shown);
		this.throttle.reset();
		this.nearbyValue = start ? this.findNearby(start) : [];
		let initialState: DriveActivityState | null = null;
		if (this.deps.liveActivity && start) {
			initialState = buildActivityState(this.nearbyValue, this.rules.alertRadiusM, this.now());
			this.throttle.shouldSend(initialState, this.now());
		}
		try {
			this.listener = await this.deps.native.addListener('position', (p) => this.enqueue(p));
			if (this.stopRequested) {
				await this.shutdown();
				return;
			}
			await this.deps.native.start({
				distanceFilterM: 25,
				liveActivity: this.deps.liveActivity,
				initialState,
				shownIds: shown
			});
		} catch (err) {
			this.report('The background drive mode did not start', err);
			await this.release();
			this.stateValue = 'stopped';
			throw err;
		}
		// stop() ran while the native start was not complete. Stop the native session now, after its start.
		if (this.stopRequested) {
			await this.shutdown();
			return;
		}
		this.stateValue = 'running';
	}

	/**
	 * Stop the location session and end the Live Activity.
	 * When start() still waits for the native side, stop() sets a flag and waits for start(). Then start() stops the session.
	 */
	async stop(): Promise<void> {
		if (this.stateValue === 'starting') {
			this.stopRequested = true;
			await this.pendingStart;
			return;
		}
		if (this.stateValue !== 'running') return;
		await this.shutdown();
	}

	private async shutdown(): Promise<void> {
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
		if (this.stopRequested) return;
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
		// A stale position can come in a burst after iOS suspended the web view.
		// Its distances are old. It must not make an alert or replace the Live Activity of the native fallback.
		if (!Number.isFinite(p.timestamp) || nowMs - p.timestamp > this.rules.maxPositionAgeMs) return;
		this.nearbyValue = this.findNearby(p);
		if (this.deps.isVisible()) {
			await this.markVisibleSeen();
		} else {
			const pick = this.gate.consider(this.nearbyValue, nowMs);
			if (pick) {
				this.nativeSeen.add(pick.id);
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

	/**
	 * Mark the listings on the screen as seen in the web gate and in the native gate.
	 * Then a listing that the person saw on a card gets no alert after the person locks the phone.
	 */
	private async markVisibleSeen(): Promise<void> {
		const ids = [...(this.deps.visibleIds ? this.deps.visibleIds() : this.nearbyValue.map((n) => n.id))];
		this.gate.markSeen(ids);
		const fresh = ids.filter((id) => !this.nativeSeen.has(id));
		if (fresh.length === 0) return;
		for (const id of fresh) this.nativeSeen.add(id);
		try {
			await this.deps.native.markSeen({ ids: fresh });
		} catch (err) {
			this.report('The native gate did not get the seen listings', err);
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
