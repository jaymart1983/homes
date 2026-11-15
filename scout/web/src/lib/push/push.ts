// Web Push in the browser (MOB-01). The app gives the VAPID public key. The browser makes a subscription.
// The app stores it (POST /api/push/subscriptions). The worker sends each push through scout.egress.
//
// iPhone rule: Web Push works only in the app from the Home Screen (iOS 16.4 or later).
// The permission request must come from a tap.
import { api } from '../api';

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

async function store(sub: PushSubscription): Promise<PushDevice> {
	const json = sub.toJSON();
	const r = await api<{ subscription: PushDevice }>('/api/push/subscriptions', {
		method: 'POST',
		body: { endpoint: json.endpoint, keys: json.keys, device_label: deviceLabel() }
	});
	try {
		localStorage.setItem(SYNC_KEY, String(Date.now()));
		localStorage.setItem(DEVICE_KEY, String(r.subscription.id));
	} catch {
		// Storage can be off. The next app start then sends the subscription again.
	}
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

/** Send the subscription of this browser again, one time each day at most. A browser can renew it. */
export async function syncPush(): Promise<void> {
	if (pushSupport() !== 'ok' || permission() !== 'granted') return;
	try {
		const last = Number(localStorage.getItem(SYNC_KEY) ?? 0);
		if (Date.now() - last < SYNC_EVERY_MS) return;
	} catch {
		// Storage can be off. Then send the subscription.
	}
	const sub = await currentSubscription();
	if (sub) await store(sub);
}
