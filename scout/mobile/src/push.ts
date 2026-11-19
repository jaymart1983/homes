// Native push registration for the phone shells (MOB-02 for APNs, MOB-03 for FCM, M8b for the badge).
//
// Flow:
// 1. The web app calls window.scoutShell.enablePush() from a tap on its "Enable notifications" button.
//    The shell asks for the permission. Then it registers with APNs (iPhone) or FCM (Android).
// 2. The plugin gives a device token. The shell sends the token to the Scout API (TOKEN_PATH).
//    The server stores it in ops.push_subscription (platform 'ios' or 'android', endpoint = token).
//    A tap always sends the token, also when the same token went to the server a short time ago. The server
//    can have disabled the row (an answer of APNs or FCM), or the person can have removed the device in
//    Settings. The POST turns the row on again.
// 3. At each start and resume with the permission, the shell registers again. A changed token goes to the server.
//    The shell also sends the token again when the session or the device label changes. Thus the token moves
//    to the person who is logged in, and the server sees a new build at once.
// 4. A tap on a notification opens the app path in data.link (ops.notification.link). The shell checks the path.
// 5. Badge: the number on the app icon is the count of unread notifications. The web app shows the same
//    count on the Profile button (GET /api/notifications, unread_count). A push with a badge value sets it
//    (aps.badge on the iPhone, notification_count on Android). The shell also sets it at each start and
//    resume from GET /api/notifications?unread=1, and when the web app calls window.scoutShell.setBadge(count).
//    The count 0 also removes the delivered File and AiR notifications.
//
// API contract (the push hub package implements the route):
//   POST /api/push/subscriptions
//   Headers: Content-Type: application/json, X-CSRF-Token: <value of the __Host-scout_csrf cookie>
//   Body: { "platform": "ios" | "android", "endpoint": "<device token>", "device_label": "<text, 120 characters or fewer>" }
//   Answer: 200 or 201 with { "subscription": { "id": <number>, ... } }. A 401 means no session.
//   The shell tries again at the next start or resume.
//   DELETE /api/push/subscriptions/<id> with the same CSRF header removes the target of the caller.
//   The web app calls window.scoutShell.disablePush() before a logout. The shell then sends the DELETE
//   request and stops the registration with APNs or FCM. The phone then shows no notification of that person.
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
	unregister(): Promise<void>;
	addListener(event: 'registration', fn: (token: Token) => void): Promise<ListenerHandle>;
	addListener(event: 'registrationError', fn: (err: { error: string }) => void): Promise<ListenerHandle>;
	addListener(event: 'pushNotificationActionPerformed', fn: (action: ActionPerformed) => void): Promise<ListenerHandle>;
}

export interface KeyValueStore {
	getItem(key: string): string | null;
	setItem(key: string, value: string): void;
}

export interface HttpAnswer {
	status: number;
	body: unknown;
}

export interface PushDeps {
	plugin: PushPlugin | undefined;
	platform: NativePlatform;
	deviceLabel: string;
	storage: KeyValueStore;
	/** Send a JSON request to the app origin. Return the HTTP status and the JSON body (null without one). */
	request(method: 'POST' | 'DELETE', path: string, body: unknown, headers: Record<string, string>): Promise<HttpAnswer>;
	/** Return the SHA-256 of the text as hexadecimal text. */
	digest(text: string): Promise<string>;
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
	if (state === 'granted') {
		// The tap must send the token. The 7-day skip does not apply to the next upload.
		requestRenew(deps.storage);
		await deps.plugin.register();
	}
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
	/** Session marker of the upload (sessionMark). It is not the CSRF value. */
	session: string;
	/** Device label of the upload. It holds the build number. */
	label: string;
	/** Row id of the target on the server, or null when the answer had no id. */
	id: number | null;
	/** True after a tap on "Turn on push" or "Renew push". The next upload ignores the 7-day skip. */
	renew: boolean;
}

function storedToken(storage: KeyValueStore): StoredToken | null {
	try {
		const raw = storage.getItem(TOKEN_KEY);
		if (!raw) return null;
		const v = JSON.parse(raw) as Partial<StoredToken>;
		if (typeof v.token !== 'string' || typeof v.at !== 'number') return null;
		return {
			token: v.token,
			at: v.at,
			// A record of an older shell has no marker. The empty marker never agrees, so the shell sends again.
			session: typeof v.session === 'string' ? v.session : '',
			label: typeof v.label === 'string' ? v.label : '',
			id: typeof v.id === 'number' && Number.isSafeInteger(v.id) && v.id > 0 ? v.id : null,
			renew: v.renew === true
		};
	} catch {
		// A damaged value means: send the token again.
	}
	return null;
}

function forgetStoredToken(storage: KeyValueStore): void {
	try {
		storage.setItem(TOKEN_KEY, '');
	} catch {
		// Without storage there is no record to remove.
	}
}

/**
 * Mark the stored record, so that the next upload of the token ignores the 7-day skip.
 * The mark is in storage, not in memory. Thus it stays until an upload succeeds, also after a restart
 * or an upload without a session. Without a record there is no skip, so there is nothing to mark.
 */
function requestRenew(storage: KeyValueStore): void {
	const prev = storedToken(storage);
	if (!prev || prev.renew) return;
	try {
		storage.setItem(TOKEN_KEY, JSON.stringify({ ...prev, renew: true } satisfies StoredToken));
	} catch {
		// Without the mark the shell sends the token at the usual refresh time.
		forgetStoredToken(storage);
	}
}

/**
 * Return a marker of the current session, or '' when the shell cannot make one.
 * The marker is a SHA-256 of the CSRF cookie value. Each login makes a new CSRF value, so the marker
 * changes when an other person logs in. The shell stores only the marker, not the CSRF value.
 */
export async function sessionMark(deps: Pick<PushDeps, 'digest'>, csrf: string): Promise<string> {
	if (!csrf) return '';
	try {
		const mark = await deps.digest(`scout-shell-push-session:${csrf}`);
		return /^[0-9a-f]{64}$/.test(mark) ? mark : '';
	} catch {
		return '';
	}
}

/** True if the token is valid in form. APNs tokens are hex. FCM tokens use base64url characters and a colon. */
export function validToken(token: unknown): token is string {
	return typeof token === 'string' && token.length >= 32 && token.length <= 1024 && /^[A-Za-z0-9_:.-]+$/.test(token);
}

function targetId(body: unknown): number | null {
	const id: unknown = (body as { subscription?: { id?: unknown } } | null)?.subscription?.id;
	return typeof id === 'number' && Number.isSafeInteger(id) && id > 0 ? id : null;
}

export type UploadResult = 'sent' | 'skipped' | 'no-session' | 'failed' | 'invalid';

/**
 * Send the device token to the server.
 * The shell skips the upload only when all of these are the same as at the last upload, less than 7 days ago:
 * the token, the session marker and the device label. A new login thus moves the token to that person at once.
 * The shell never skips the upload with the option force, or after a tap on "Turn on push" (enablePush).
 */
export async function uploadToken(deps: PushDeps, token: unknown, options: { force?: boolean } = {}): Promise<UploadResult> {
	if (!validToken(token)) return 'invalid';
	const csrf = csrfFromCookies(deps.cookies());
	if (!csrf) return 'no-session';
	const session = await sessionMark(deps, csrf);
	const label = deps.deviceLabel.slice(0, 120);
	const prev = storedToken(deps.storage);
	if (
		!options.force &&
		prev &&
		!prev.renew &&
		prev.token === token &&
		session !== '' &&
		prev.session === session &&
		prev.label === label &&
		deps.now() - prev.at < TOKEN_REFRESH_MS
	) {
		return 'skipped';
	}
	let answer: HttpAnswer;
	try {
		answer = await deps.request('POST', TOKEN_PATH, { platform: deps.platform, endpoint: token, device_label: label }, { 'X-CSRF-Token': csrf });
	} catch {
		deps.log('Scout shell: the device token upload failed. The shell tries again at the next start.');
		return 'failed';
	}
	const status = answer.status;
	if (status === 401 || status === 403) return 'no-session';
	if (status < 200 || status >= 300) {
		deps.log(`Scout shell: the server refused the device token with status ${status}.`);
		return 'failed';
	}
	try {
		const record: StoredToken = { token, at: deps.now(), session, label, id: targetId(answer.body), renew: false };
		deps.storage.setItem(TOKEN_KEY, JSON.stringify(record));
	} catch {
		// Storage can be full or blocked. The shell sends the token again at the next start.
	}
	return 'sent';
}

export type DisableResult = 'removed' | 'local-only' | 'unavailable';

/**
 * Stop native push on this phone for the person who is logged in. The web app calls this before a logout.
 * 1. Remove the target on the server, if the shell knows its id and the session is the session of the upload.
 * 2. Remove the local record. The next login sends the token again.
 * 3. Stop the registration with APNs or FCM. The phone then shows no notification until the next registration.
 * 'removed': the server has no target for this phone. 'local-only': steps 2 and 3 only.
 */
export async function disablePush(deps: PushDeps): Promise<DisableResult> {
	if (!deps.plugin) return 'unavailable';
	let removed = false;
	const prev = storedToken(deps.storage);
	const csrf = csrfFromCookies(deps.cookies());
	if (prev && prev.id !== null && csrf && prev.session !== '' && prev.session === (await sessionMark(deps, csrf))) {
		try {
			const { status } = await deps.request('DELETE', `${TOKEN_PATH}/${prev.id}`, undefined, { 'X-CSRF-Token': csrf });
			// 404: the target is not there or belongs to an other person. Nothing remains to remove for this person.
			removed = (status >= 200 && status < 300) || status === 404;
			if (!removed) deps.log(`Scout shell: the server did not remove the push target (status ${status}).`);
		} catch {
			deps.log('Scout shell: the request to remove the push target failed.');
		}
	}
	forgetStoredToken(deps.storage);
	try {
		await deps.plugin.unregister();
	} catch {
		deps.log('Scout shell: the phone did not stop the push registration.');
	}
	return removed ? 'removed' : 'local-only';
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
	/** Forget the last token. Use it after disablePush. The token is not valid after that call. */
	forget(): void;
}

/** Add the push listeners. */
export async function attachPushListeners(deps: PushDeps): Promise<PushListeners> {
	const plugin = deps.plugin;
	if (!plugin) return { detach: async () => {}, retry: async () => 'skipped', forget: () => {} };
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
		retry: () => (lastToken ? uploadToken(deps, lastToken) : Promise.resolve('skipped')),
		forget: () => {
			lastToken = null;
		}
	};
}

// Badge -----------------------------------------------------------------------------------------------

/** The unread notifications of the person. The answer holds unread_count (scout/scout/api/notifications.py). */
export const NOTIFICATIONS_PATH = '/api/notifications?unread=1';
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

/** Return the count of unread notifications from the answer of GET /api/notifications. */
export function unreadCount(body: unknown): number | null {
	if (!body || typeof body !== 'object' || Array.isArray(body)) return null;
	return badgeCount((body as { unread_count?: unknown }).unread_count);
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

/** Read the count of unread notifications from the server and set the badge. Without a session, keep the badge. */
export async function refreshBadge(deps: BadgeDeps): Promise<BadgeRefresh> {
	if (!deps.badge) return 'unavailable';
	let res: { status: number; body: unknown };
	try {
		res = await deps.get(NOTIFICATIONS_PATH);
	} catch {
		return 'failed';
	}
	if (res.status === 401 || res.status === 403) return 'no-session';
	if (res.status !== 200) return 'failed';
	const count = unreadCount(res.body);
	if (count === null) return 'failed';
	return (await setBadge(deps, count)) ? 'set' : 'failed';
}
