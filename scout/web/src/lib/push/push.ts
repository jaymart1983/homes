// Web Push in the browser (MOB-01). The app gives the VAPID public key. The browser makes a subscription.
// The app stores it (POST /api/push/subscriptions). The worker sends each push through scout.egress.
//
// iPhone rule: Web Push works only in the app from the Home Screen (iOS 16.4 or later).
// The permission request must come from a tap.
//
// Only the tap "Turn on push" adds a device or turns on a disabled device. The daily sync sends
// "renew": true. The server then updates an enabled device of the person only.
import { api, ApiError } from '../api';

export interface PushConfig {
	public_key: string | null;
	provider_enabled: boolean;
}

export interface PushDevice {
	id: number;
	platform: string;
	device_label: string | null;
	service_host: string;
	created_at: string;
	last_success_at: string | null;
	failure_count: number;
	disabled_at: string | null;
}

export type PushSupport = 'ok' | 'needs-install' | 'unsupported';

export type ShellPushState = 'granted' | 'denied' | 'prompt' | 'unavailable';

/**
 * The API of the phone shell (M8b, scout/mobile/src/shell.ts). It exists only in the iPhone app and the
 * Android app. The shell registers with APNs or FCM and sends the device token to the server.
 */
export interface ShellApi {
	platform: 'ios' | 'android';
	enablePush(): Promise<ShellPushState>;
	pushState(): Promise<ShellPushState>;
	setBadge?(count: number): Promise<boolean>;
	/** MOB-02: remove the push target of this phone and stop the registration. Call it before a logout. */
	disablePush?(): Promise<string>;
}

/** Return the API of the phone shell, or null in a browser. */
export function shellApi(): ShellApi | null {
	const shell = (window as Window & { scoutShell?: ShellApi }).scoutShell;
	return shell && typeof shell.enablePush === 'function' && typeof shell.pushState === 'function' ? shell : null;
}

/**
 * Before a logout in the phone app: remove the push target of this phone (MOB-02).
 * Without this step the phone shows the notifications of the person who logged out.
 * The call needs the session, so it must run before POST /api/auth/logout. A failure does not stop the logout.
 */
export async function disableShellPush(timeoutMs = 9000): Promise<void> {
	const shell = shellApi();
	if (!shell || typeof shell.disablePush !== 'function') return;
	try {
		await Promise.race([shell.disablePush(), new Promise((resolve) => setTimeout(resolve, timeoutMs))]);
	} catch {
		// The logout continues. The next login on this phone moves the push target to that person.
	}
}

const SYNC_KEY = 'scout.push.synced';
const DEVICE_KEY = 'scout.push.device';
const SYNC_EVERY_MS = 24 * 3600 * 1000;

function isIos(): boolean {
	return /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
}

export function isStandalone(): boolean {
	return (
		window.matchMedia?.('(display-mode: standalone)').matches === true ||
		(navigator as Navigator & { standalone?: boolean }).standalone === true
	);
}

export function pushSupport(): PushSupport {
	const hasApi = 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;
	if (isIos() && !isStandalone()) return 'needs-install';
	return hasApi ? 'ok' : 'unsupported';
}

export function permission(): NotificationPermission | 'unsupported' {
	return 'Notification' in window ? Notification.permission : 'unsupported';
}

/** Return a label for this device, for example "iPhone, Safari". The label holds no id. */
export function deviceLabel(): string {
	const ua = navigator.userAgent;
	const device = /iPhone/.test(ua) ? 'iPhone' : /iPad/.test(ua) ? 'iPad' : /Android/.test(ua) ? 'Android phone' : 'Computer';
	const browser = /Edg\//.test(ua) ? 'Edge' : /Firefox\//.test(ua) ? 'Firefox' : /Chrome\//.test(ua) ? 'Chrome' : /Safari\//.test(ua) ? 'Safari' : 'Browser';
	return `${device}, ${browser}`;
}

export function keyBytes(base64url: string): Uint8Array<ArrayBuffer> {
	const pad = '='.repeat((4 - (base64url.length % 4)) % 4);
	const raw = atob((base64url + pad).replace(/-/g, '+').replace(/_/g, '/'));
	const out = new Uint8Array(new ArrayBuffer(raw.length));
	for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
	return out;
}

function sameKey(sub: PushSubscription, key: Uint8Array): boolean {
	const current = sub.options?.applicationServerKey;
	if (!current) return false;
	const a = new Uint8Array(current);
	return a.length === key.length && a.every((v, i) => v === key[i]);
}

function markSynced(deviceId: number | null): void {
	try {
		localStorage.setItem(SYNC_KEY, String(Date.now()));
		if (deviceId === null) localStorage.removeItem(DEVICE_KEY);
		else localStorage.setItem(DEVICE_KEY, String(deviceId));
	} catch {
		// Storage can be off. The next app start then sends the subscription again.
	}
}

async function store(sub: PushSubscription, renew = false): Promise<PushDevice> {
	const json = sub.toJSON();
	const r = await api<{ subscription: PushDevice }>('/api/push/subscriptions', {
		method: 'POST',
		body: { endpoint: json.endpoint, keys: json.keys, device_label: deviceLabel(), renew }
	});
	markSynced(r.subscription.id);
	return r.subscription;
}

/** Ask for the permission, make the subscription and store it. Call this from a tap only. */
export async function enablePush(): Promise<PushDevice> {
	if (pushSupport() !== 'ok') throw new Error('This browser cannot receive push messages here.');
	const config = await api<PushConfig>('/api/push/config');
	if (!config.public_key) throw new Error('The server has no push key. The owner sets SCOUT_VAPID_PUBLIC_KEY.');
	const result = await Notification.requestPermission();
	if (result !== 'granted') throw new Error('Notifications are blocked. Allow them in the phone settings for Scout.');
	const reg = await navigator.serviceWorker.ready;
	const key = keyBytes(config.public_key);
	let sub = await reg.pushManager.getSubscription();
	if (sub && !sameKey(sub, key)) {
		await sub.unsubscribe();
		sub = null;
	}
	sub ??= await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
	return store(sub);
}

/** Return the server id of the push device of this browser, or null. */
export function localDeviceId(): number | null {
	try {
		const id = Number(localStorage.getItem(DEVICE_KEY));
		return Number.isInteger(id) && id > 0 ? id : null;
	} catch {
		return null;
	}
}

/** Return the subscription of this browser, or null. */
export async function currentSubscription(): Promise<PushSubscription | null> {
	if (pushSupport() !== 'ok') return null;
	const reg = await navigator.serviceWorker.getRegistration();
	return (await reg?.pushManager.getSubscription()) ?? null;
}

/** End the subscription of this browser. The server row goes with DELETE /api/push/subscriptions/{id}. */
export async function disableLocalPush(): Promise<void> {
	const sub = await currentSubscription();
	await sub?.unsubscribe();
}

/**
 * Send the keys of this browser again, one time each day at most. A browser can renew them.
 *
 * The sync never adds a device and never turns on a disabled device. These cases end the subscription of
 * this browser, so that Settings shows "Turn on push on this device":
 * - The subscription has an old VAPID key. The push service refuses each push to it.
 * - The server has no enabled device for it. The worker disabled it, or a person removed it in Settings.
 */
export async function syncPush(): Promise<void> {
	if (pushSupport() !== 'ok' || permission() !== 'granted') return;
	try {
		const last = Number(localStorage.getItem(SYNC_KEY) ?? 0);
		if (Date.now() - last < SYNC_EVERY_MS) return;
	} catch {
		// Storage can be off. Then send the subscription.
	}
	const sub = await currentSubscription();
	if (!sub) return;
	const config = await api<PushConfig>('/api/push/config');
	if (!config.public_key) return;
	if (!sameKey(sub, keyBytes(config.public_key))) {
		await sub.unsubscribe();
		markSynced(null);
		return;
	}
	try {
		await store(sub, true);
	} catch (err) {
		if (!(err instanceof ApiError) || err.status !== 404) throw err;
		await sub.unsubscribe();
		markSynced(null);
	}
}
