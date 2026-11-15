// Native push registration for the phone shells (MOB-02 for APNs, MOB-03 for FCM, M8b for mail and badge).
//
// Flow:
// 1. The web app calls window.scoutShell.enablePush() from a tap on its "Enable notifications" button.
//    The shell asks for the permission. Then it registers with APNs (iPhone) or FCM (Android).
// 2. The plugin gives a device token. The shell sends the token to the Scout API (TOKEN_PATH).
//    The server stores it in ops.push_subscription (platform 'ios' or 'android', endpoint = token).
// 3. At each start with the permission, the shell registers again. A changed token goes to the server.
// 4. A tap on a notification opens the app path in data.link (ops.notification.link). The shell checks the path.
// 5. Badge (M8b): the number on the app icon is the count of unread Inbox threads. Each mail push sets it
//    (aps.badge on the iPhone, notification_count on Android). The shell also sets it at each start and
//    resume from GET /api/mail/mailboxes, and when the web app calls window.scoutShell.setBadge(count).
//    The count 0 also removes the delivered mail notifications.
//
// API contract (the push hub package implements the route):
//   POST /api/push/subscriptions
//   Headers: Content-Type: application/json, X-CSRF-Token: <value of the __Host-scout_csrf cookie>
//   Body: { "platform": "ios" | "android", "endpoint": "<device token>", "device_label": "<text, 120 characters or fewer>" }
//   Answer: 200 or 201. A 401 means no session. The shell tries again at the next start or resume.
//   The server accepts an APNs token of 64 to 200 hexadecimal characters and an FCM token of 32 to 1024
//   characters (scout/scout/jobs/push_native.py, valid_device_token).
import type { ActionPerformed, PermissionStatus, PushNotificationSchema, Token } from '@capacitor/push-notifications';
import { safeAppPath } from './links.ts';

export const TOKEN_PATH = '/api/push/subscriptions';
export const TOKEN_KEY = 'scout.shell.pushToken';
/** Send the same token again after this time, so that the server sees that the device is alive. */
export const TOKEN_REFRESH_MS = 7 * 24 * 60 * 60 * 1000;
const CSRF_COOKIE = '__Host-scout_csrf';

export type NativePlatform = 'ios' | 'android';
export type PushState = 'granted' | 'denied' | 'prompt' | 'unavailable';

interface ListenerHandle {
	remove(): Promise<void>;
}

/** The part of the Capacitor PushNotifications plugin that the shell uses. */
export interface PushPlugin {
	checkPermissions(): Promise<PermissionStatus>;
	requestPermissions(): Promise<PermissionStatus>;
	register(): Promise<void>;
	addListener(event: 'registration', fn: (token: Token) => void): Promise<ListenerHandle>;
	addListener(event: 'registrationError', fn: (err: { error: string }) => void): Promise<ListenerHandle>;
	addListener(event: 'pushNotificationActionPerformed', fn: (action: ActionPerformed) => void): Promise<ListenerHandle>;
}

export interface KeyValueStore {
	getItem(key: string): string | null;
	setItem(key: string, value: string): void;
}

export interface PushDeps {
	plugin: PushPlugin | undefined;
	platform: NativePlatform;
	deviceLabel: string;
	storage: KeyValueStore;
	/** Send a JSON POST to the app origin. Return the HTTP status. */
	post(path: string, body: unknown, headers: Record<string, string>): Promise<number>;
	/** Read the cookie string of the page. */
	cookies(): string;
	navigate(path: string): void;
	now(): number;
	log(message: string): void;
}

export function csrfFromCookies(cookieText: string): string {
	for (const part of cookieText.split(';')) {
		const [name, ...rest] = part.trim().split('=');
		if (name === CSRF_COOKIE) {
			try {
				return decodeURIComponent(rest.join('='));
			} catch {
				return '';
			}
		}
	}
	return '';
}

function mapState(status: PermissionStatus | undefined): PushState {
	switch (status?.receive) {
		case 'granted':
			return 'granted';
		case 'denied':
			return 'denied';
		case 'prompt':
		case 'prompt-with-rationale':
			return 'prompt';
		default:
			return 'unavailable';
	}
}

/** Return the permission state. This call never shows a prompt. */
export async function pushState(deps: PushDeps): Promise<PushState> {
	if (!deps.plugin) return 'unavailable';
	try {
		return mapState(await deps.plugin.checkPermissions());
	} catch {
		return 'unavailable';
	}
}

/** Ask for the permission if necessary, then register. Call this only from a tap of the person. */
export async function enablePush(deps: PushDeps): Promise<PushState> {
	if (!deps.plugin) return 'unavailable';
	let state = await pushState(deps);
	if (state === 'prompt') {
		try {
			state = mapState(await deps.plugin.requestPermissions());
		} catch {
			return 'unavailable';
		}
	}
	if (state === 'granted') await deps.plugin.register();
	return state;
}

/** At a start or a resume: register again only if the person already gave the permission. */
export async function refreshPush(deps: PushDeps): Promise<void> {
	if ((await pushState(deps)) === 'granted') {
		try {
			await deps.plugin?.register();
		} catch {
			deps.log('Scout shell: the push registration failed. The shell tries again at the next start.');
		}
	}
}

interface StoredToken {
	token: string;
	at: number;
}

function storedToken(storage: KeyValueStore): StoredToken | null {
	try {
		const raw = storage.getItem(TOKEN_KEY);
		if (!raw) return null;
		const v = JSON.parse(raw) as Partial<StoredToken>;
		if (typeof v.token === 'string' && typeof v.at === 'number') return { token: v.token, at: v.at };
	} catch {
		// A damaged value means: send the token again.
	}
	return null;
}

/** True if the token is valid in form. APNs tokens are hex. FCM tokens use base64url characters and a colon. */
export function validToken(token: unknown): token is string {
	return typeof token === 'string' && token.length >= 32 && token.length <= 1024 && /^[A-Za-z0-9_:.-]+$/.test(token);
}

export type UploadResult = 'sent' | 'skipped' | 'no-session' | 'failed' | 'invalid';

export async function uploadToken(deps: PushDeps, token: unknown): Promise<UploadResult> {
	if (!validToken(token)) return 'invalid';
	const prev = storedToken(deps.storage);
	if (prev && prev.token === token && deps.now() - prev.at < TOKEN_REFRESH_MS) return 'skipped';
	const csrf = csrfFromCookies(deps.cookies());
	if (!csrf) return 'no-session';
	let status: number;
	try {
		status = await deps.post(
			TOKEN_PATH,
			{ platform: deps.platform, endpoint: token, device_label: deps.deviceLabel.slice(0, 120) },
			{ 'X-CSRF-Token': csrf }
		);
	} catch {
		deps.log('Scout shell: the device token upload failed. The shell tries again at the next start.');
		return 'failed';
	}
	if (status === 401 || status === 403) return 'no-session';
	if (status < 200 || status >= 300) {
		deps.log(`Scout shell: the server refused the device token with status ${status}.`);
		return 'failed';
	}
	try {
		deps.storage.setItem(TOKEN_KEY, JSON.stringify({ token, at: deps.now() } satisfies StoredToken));
	} catch {
		// Storage can be full or blocked. The shell sends the token again at the next start.
	}
	return 'sent';
}

/** Return the app path of a notification, or null. */
export function linkOfNotification(n: PushNotificationSchema | undefined): string | null {
	const data: unknown = n?.data;
	if (!data || typeof data !== 'object') return null;
	return safeAppPath((data as Record<string, unknown>).link);
}

export interface PushListeners {
	/** Remove the listeners. */
	detach(): Promise<void>;
	/** Send the last token again. Use it at a resume, because the first upload can have had no session. */
	retry(): Promise<UploadResult>;
}

/** Add the push listeners. */
export async function attachPushListeners(deps: PushDeps): Promise<PushListeners> {
	const plugin = deps.plugin;
	if (!plugin) return { detach: async () => {}, retry: async () => 'skipped' };
	let lastToken: string | null = null;
	const handles = await Promise.all([
		plugin.addListener('registration', (t) => {
			lastToken = t.value;
			void uploadToken(deps, t.value);
		}),
		plugin.addListener('registrationError', () => {
			deps.log('Scout shell: the push service refused the registration.');
		}),
		plugin.addListener('pushNotificationActionPerformed', (action) => {
			const path = linkOfNotification(action.notification);
			if (path) deps.navigate(path);
		})
	]);
	return {
		detach: async () => {
			await Promise.all(handles.map((h) => h.remove()));
		},
		// A token from a time without a session goes to the server at the next resume.
		retry: () => (lastToken ? uploadToken(deps, lastToken) : Promise.resolve('skipped'))
	};
}

// Badge (M8b) -----------------------------------------------------------------------------------------

export const MAILBOXES_PATH = '/api/mail/mailboxes';
export const MAX_BADGE = 9999;

/** The badge method of the local plugin ScoutShell (ScoutShellPlugin.swift, ScoutShellPlugin.java). */
export interface BadgePlugin {
	setBadge(options: { count: number }): Promise<unknown>;
}

export interface BadgeDeps {
	badge: BadgePlugin | undefined;
	/** Send a GET to the app origin. Return the HTTP status and the JSON body. */
	get(path: string): Promise<{ status: number; body: unknown }>;
	log(message: string): void;
}

/** Return the count as a whole number from 0 to MAX_BADGE, or null when the value is not a valid count. */
export function badgeCount(value: unknown): number | null {
	if (typeof value !== 'number' || !Number.isInteger(value) || value < 0) return null;
	return Math.min(value, MAX_BADGE);
}

/** Return the count of unread threads of the own Inbox from the answer of GET /api/mail/mailboxes. */
export function inboxUnread(body: unknown): number | null {
	const own = (body as { own?: { mailboxes?: unknown } } | null)?.own;
	const boxes: unknown = own?.mailboxes;
	if (!Array.isArray(boxes)) return null;
	for (const box of boxes as { role?: unknown; unread_threads?: unknown }[]) {
		if (box && box.role === 'inbox') return badgeCount(box.unread_threads);
	}
	return null;
}

/** Set the number on the app icon. Return true when the native plugin accepted the count. */
export async function setBadge(deps: BadgeDeps, value: unknown): Promise<boolean> {
	const count = badgeCount(value);
	if (count === null || !deps.badge) return false;
	try {
		await deps.badge.setBadge({ count });
		return true;
	} catch {
		deps.log('Scout shell: the app could not set the badge.');
		return false;
	}
}

export type BadgeRefresh = 'set' | 'no-session' | 'failed' | 'unavailable';

/** Read the count of unread Inbox threads from the server and set the badge. Without a session, keep the badge. */
export async function refreshBadge(deps: BadgeDeps): Promise<BadgeRefresh> {
	if (!deps.badge) return 'unavailable';
	let res: { status: number; body: unknown };
	try {
		res = await deps.get(MAILBOXES_PATH);
	} catch {
		return 'failed';
	}
	if (res.status === 401 || res.status === 403) return 'no-session';
	if (res.status !== 200) return 'failed';
	const count = inboxUnread(res.body);
	if (count === null) return 'failed';
	return (await setBadge(deps, count)) ? 'set' : 'failed';
}
