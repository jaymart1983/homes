// Unit tests of the background drive controller and the native bridge (OPT-DRIVE). A fake plugin replaces the iPhone.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { nativeDrive, type DriveStartOptions, type NativeDrive } from '../../src/lib/drive-background/bridge.ts';
import { BackgroundDriveController } from '../../src/lib/drive-background/controller.ts';
import { buildSwitchOn } from '../../src/lib/drive-background/switch.ts';
import type { DriveActivityState, DriveNotice, DrivePosition, ListingFeature } from '../../src/lib/drive-background/types.ts';

const SLC = { lat: 40.7608, lon: -111.891 };
const M_PER_DEG_LAT = 111_194.93;
const T0 = Date.parse('2026-11-14T18:00:00Z');

function feature(id: number, dNorthM: number, listDate = '2026-11-12'): ListingFeature {
	return {
		type: 'Feature',
		id,
		geometry: { type: 'Point', coordinates: [SLC.lon, SLC.lat + dNorthM / M_PER_DEG_LAT] },
		properties: { status: 'active', list_price: 450_000, beds: 4, baths: 3, list_date: listDate }
	};
}

function at(dNorthM: number, accuracy = 10): DrivePosition {
	return { lat: SLC.lat + dNorthM / M_PER_DEG_LAT, lon: SLC.lon, accuracy, timestamp: T0 };
}

class FakeNative implements NativeDrive {
	calls: string[] = [];
	notices: DriveNotice[] = [];
	states: DriveActivityState[] = [];
	started: DriveStartOptions | null = null;
	listener: ((p: DrivePosition) => void) | null = null;
	failStart = false;
	failNotify = false;

	async status() {
		return { enabled: true, location: 'whenInUse', activitiesEnabled: true, notificationsEnabled: true };
	}
	async start(opts: DriveStartOptions) {
		this.calls.push('start');
		if (this.failStart) throw new Error('The native switch is off.');
		this.started = opts;
	}
	async stop() {
		this.calls.push('stop');
	}
	async notify(n: DriveNotice) {
		this.calls.push('notify');
		if (this.failNotify) throw new Error('Notifications are not permitted.');
		this.notices.push(n);
	}
	async updateActivity(s: DriveActivityState) {
		this.calls.push('update');
		this.states.push(s);
	}
	async endActivity() {
		this.calls.push('end');
	}
	acks: number[] = [];
	async ack(p: { timestamp: number }) {
		this.acks.push(p.timestamp);
	}
	async addListener(_event: 'position', fn: (p: DrivePosition) => void) {
		this.calls.push('listen');
		this.listener = fn;
		return {
			remove: async () => {
				this.calls.push('unlisten');
				this.listener = null;
			}
		};
	}
}

function setup(opts: { visible?: boolean; liveActivity?: boolean; features?: ListingFeature[] } = {}) {
	const native = new FakeNative();
	let now = T0;
	const visible = { value: opts.visible ?? false };
	const errors: string[] = [];
	const c = new BackgroundDriveController({
		native,
		listings: () => opts.features ?? [feature(1, 300), feature(2, 2_000), feature(3, 500, '2025-01-01')],
		isVisible: () => visible.value,
		now: () => now,
		liveActivity: opts.liveActivity ?? true,
		onError: (m) => errors.push(m)
	});
	return { c, native, visible, errors, tick: (ms: number) => (now += ms) };
}

describe('BackgroundDriveController', () => {
	it('starts the listener before the native session and passes the first Live Activity state', async () => {
		const { c, native } = setup();
		await c.start([], at(0));
		assert.equal(c.state, 'running');
		assert.deepEqual(native.calls, ['listen', 'start']);
		assert.equal(native.started?.liveActivity, true);
		assert.deepEqual(native.started?.initialState?.items.map((i) => i.id), [1, 3, 2]);
	});

	it('sends one notification for a new listing that comes inside the alert radius in the background', async () => {
		const { c, native, tick } = setup();
		await c.start([], at(-5_000));
		await c.handlePosition(at(-1_000));
		assert.equal(native.notices.length, 0);
		tick(1_000);
		await c.handlePosition(at(0));
		assert.equal(native.notices.length, 1);
		assert.equal(native.notices[0].listingId, 1);
		assert.equal(native.notices[0].path, '/l/1');
		tick(120_000);
		await c.handlePosition(at(10));
		assert.equal(native.notices.length, 1, 'Listing 3 has no mark. Listing 1 had its alert.');
	});

	it('sends no notification while the page is visible', async () => {
		const { c, native } = setup({ visible: true });
		await c.start([], null);
		await c.handlePosition(at(0));
		assert.equal(native.notices.length, 0);
	});

	it('gives no alert for a listing that was on the screen at the start', async () => {
		const { c, native } = setup();
		await c.start([1], at(0));
		await c.handlePosition(at(0));
		assert.equal(native.notices.length, 0);
	});

	it('ignores a position with a bad accuracy or a bad value', async () => {
		const { c, native } = setup();
		await c.start([], null);
		await c.handlePosition(at(0, 500));
		await c.handlePosition({ lat: Number.NaN, lon: 0, timestamp: T0 });
		assert.equal(native.notices.length, 0);
		assert.equal(native.states.length, 0);
	});

	it('throttles the Live Activity updates', async () => {
		const { c, native, tick } = setup();
		await c.start([], null);
		await c.handlePosition(at(0));
		tick(1_000);
		await c.handlePosition(at(1_600));
		assert.equal(native.states.length, 1);
		tick(15_000);
		await c.handlePosition(at(1_600));
		assert.equal(native.states.length, 2);
	});

	it('sends no Live Activity update when the person turned it off', async () => {
		const { c, native } = setup({ liveActivity: false });
		await c.start([], at(0));
		await c.handlePosition(at(0));
		await c.stop();
		assert.equal(native.states.length, 0);
		assert.ok(!native.calls.includes('end'));
		assert.equal(native.started?.initialState, null);
	});

	it('processes positions from the native listener in order', async () => {
		const { c, native } = setup();
		await c.start([], null);
		native.listener?.(at(0));
		native.listener?.(at(10));
		await c.idle();
		assert.equal(native.notices.length, 1);
		assert.deepEqual(native.acks, [T0, T0], 'The controller acks each processed position.');
		await c.stop();
		assert.deepEqual(native.calls.slice(-3), ['stop', 'end', 'unlisten']);
		assert.equal(c.state, 'stopped');
	});

	it('drops the queued positions when the person taps Stop', async () => {
		const { c, native } = setup();
		await c.start([], null);
		native.listener?.(at(0));
		await c.stop();
		assert.equal(native.notices.length, 0);
	});

	it('removes the listener and reports the error when the native start fails', async () => {
		const { c, native, errors } = setup();
		native.failStart = true;
		await assert.rejects(c.start([], null));
		assert.equal(c.state, 'stopped');
		assert.equal(native.listener, null);
		assert.match(errors[0], /^The background drive mode did not start: The native switch is off\.$/);
	});

	it('reports a failed notification and continues', async () => {
		const { c, native, errors } = setup();
		native.failNotify = true;
		await c.start([], null);
		await c.handlePosition(at(0));
		assert.equal(errors.length, 1);
		assert.equal(native.states.length, 1);
	});

	it('ignores positions after the stop', async () => {
		const { c, native } = setup();
		await c.start([], null);
		await c.stop();
		await c.handlePosition(at(0));
		assert.equal(native.notices.length, 0);
	});
});

describe('switches and bridge', () => {
	it('keeps the build switch off for each value other than "1"', () => {
		assert.equal(buildSwitchOn(undefined), false);
		assert.equal(buildSwitchOn({}), false);
		assert.equal(buildSwitchOn({ VITE_SCOUT_DRIVE_BACKGROUND: 'true' }), false);
		assert.equal(buildSwitchOn({ VITE_SCOUT_DRIVE_BACKGROUND: '1' }), true);
	});

	it('finds no plugin in a browser, on Android or with no plugin', () => {
		const plugin = new FakeNative();
		assert.equal(nativeDrive({}), null);
		assert.equal(nativeDrive({ Capacitor: { isNativePlatform: () => false, getPlatform: () => 'web' } }), null);
		assert.equal(
			nativeDrive({ Capacitor: { isNativePlatform: () => true, getPlatform: () => 'android', Plugins: { ScoutDrive: plugin } } }),
			null
		);
		assert.equal(nativeDrive({ Capacitor: { isNativePlatform: () => true, getPlatform: () => 'ios', Plugins: {} } }), null);
	});

	it('finds the plugin in the iPhone shell', () => {
		const plugin = new FakeNative();
		const viaPlugins = { Capacitor: { isNativePlatform: () => true, getPlatform: () => 'ios', Plugins: { ScoutDrive: plugin } } };
		assert.equal(nativeDrive(viaPlugins), plugin);
		const viaRegister = { Capacitor: { isNativePlatform: () => true, getPlatform: () => 'ios', registerPlugin: () => plugin } };
		assert.equal(nativeDrive(viaRegister), plugin);
	});
});
