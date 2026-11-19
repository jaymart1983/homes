// Scout shell script. scripts/build-shell.mjs bundles it to www/scout-shell.js.
// The iPhone shell adds it to each main-frame page as a WKUserScript at document end
// (ios/App/App/ScoutBridgeViewController.swift). It runs only on the app origin.
//
// It connects the native plugins to the web app:
// - universal links and links from the mail frame open the right view (links.ts, navigate.ts)
// - native push registration and taps on notifications (push.ts)
// - resume: the "scout:resume" event and the last view after a restart (resume.ts)
// - the TestFlight build age reminder (reminder.ts)
//
// It sets window.scoutShell for the web app:
//   window.scoutShell.platform         'ios' or 'android'
//   window.scoutShell.enablePush()     ask for the push permission and register (call it from a tap)
//   window.scoutShell.pushState()      'granted', 'denied', 'prompt' or 'unavailable' (no prompt)
//   window.scoutShell.disablePush()    remove the push target of this phone (call it before a logout)
//   window.scoutShell.build            the native build number
//   window.scoutShell.setBadge(count)  set the number on the app icon (the unread notification count)
import type { AppPlugin, URLOpenListenerEvent } from '@capacitor/app';
import { APP_ORIGIN, appPathFromUrl } from './links.ts';
import { browserNavigateHost, navigateInApp } from './navigate.ts';
import { RESTORE_HASH } from './offline.ts';
import {
	attachPushListeners,
	disablePush,
	enablePush,
	pushState,
	refreshBadge,
	refreshPush,
	setBadge,
	type BadgeDeps,
	type BadgePlugin,
	type DisableResult,
	type KeyValueStore,
	type NativePlatform,
	type PushDeps,
	type PushListeners,
	type PushPlugin,
	type PushState
} from './push.ts';
import { buildAgeDays, reminderLevel, reminderText, takeReminderSlot } from './reminder.ts';
import { BackgroundClock, RESUME_EVENT, isColdStart, pathToRestore, recordPath } from './resume.ts';

interface CapacitorGlobal {
	isNativePlatform?: () => boolean;
	getPlatform?: () => string;
	registerPlugin?: <T>(name: string) => T;
	Plugins?: Record<string, unknown>;
}

interface ShellPlugin extends Partial<BadgePlugin> {
	addListener(event: 'appLink', fn: (e: { path?: string; url?: string }) => void): Promise<{ remove(): Promise<void> }>;
}

export interface ScoutShellApi {
	platform: NativePlatform;
	build: string;
	version: string;
	enablePush(): Promise<PushState>;
	pushState(): Promise<PushState>;
	/**
	 * Remove the push target of this phone on the server and stop the registration with APNs or FCM.
	 * The web app calls it before POST /api/auth/logout, because the server call needs the session.
	 */
	disablePush(): Promise<DisableResult>;
	/** Set the number on the app icon. The count 0 also removes the delivered File and AiR notifications. */
	setBadge(count: number): Promise<boolean>;
}

type ShellWindow = Window & { Capacitor?: CapacitorGlobal; scoutShell?: ScoutShellApi; __scoutShellStarted?: boolean };

/** The longest time of one push request of the shell. A logout must not wait longer for the shell. */
const REQUEST_TIMEOUT_MS = 8000;

function plugin<T>(cap: CapacitorGlobal, name: string): T | undefined {
	try {
		if (typeof cap.registerPlugin === 'function') return cap.registerPlugin<T>(name);
	} catch {
		// Use the legacy plugin list below.
	}
	return cap.Plugins?.[name] as T | undefined;
}

function safeStorage(get: () => Storage): KeyValueStore {
	return {
		getItem: (k) => {
			try {
				return get().getItem(k);
			} catch {
				return null;
			}
		},
		setItem: (k, v) => {
			try {
				get().setItem(k, v);
			} catch {
				// Storage can be blocked or full. The shell works without it.
			}
		}
	};
}

function whenLoaded(win: Window): Promise<void> {
	if (win.document.readyState === 'complete') return Promise.resolve();
	return new Promise((resolve) => win.addEventListener('load', () => resolve(), { once: true }));
}

function showReminder(win: Window, text: string): void {
	const doc = win.document;
	const bar = doc.createElement('div');
	bar.setAttribute('role', 'status');
	bar.style.cssText =
		'position:fixed;left:8px;right:8px;top:calc(env(safe-area-inset-top) + 8px);z-index:2147483000;' +
		'padding:10px 12px;border-radius:10px;background:#7a4b00;color:#fff;font:14px/1.35 -apple-system,system-ui,sans-serif;' +
		'display:flex;gap:10px;align-items:flex-start;box-shadow:0 2px 10px rgba(0,0,0,.3)';
	const msg = doc.createElement('span');
	msg.textContent = text;
	msg.style.flex = '1';
	const close = doc.createElement('button');
	close.type = 'button';
	close.textContent = 'Close';
	close.style.cssText = 'background:transparent;color:#fff;border:1px solid #fff;border-radius:6px;padding:2px 8px;font:inherit';
	close.addEventListener('click', () => bar.remove());
	bar.append(msg, close);
	doc.body.appendChild(bar);
}

export async function startShell(win: ShellWindow): Promise<void> {
	if (win.__scoutShellStarted) return;
	if (win.location.origin !== APP_ORIGIN) return;
	const cap = win.Capacitor;
	if (!cap || cap.isNativePlatform?.() !== true) return;
	win.__scoutShellStarted = true;

	const platform: NativePlatform = cap.getPlatform?.() === 'android' ? 'android' : 'ios';
	const local = safeStorage(() => win.localStorage);
	const session = safeStorage(() => win.sessionStorage);
	const app = plugin<AppPlugin>(cap, 'App');
	const push = plugin<PushPlugin>(cap, 'PushNotifications');
	const shellPlugin = plugin<ShellPlugin>(cap, 'ScoutShell');
	const navHost = browserNavigateHost(win as Window & { __scoutNavigate?: unknown });
	const log = (m: string) => console.warn(m);

	let build = '';
	let version = '';
	try {
		const info = await app?.getInfo();
		build = info?.build ?? '';
		version = info?.version ?? '';
	} catch {
		// The build number stays empty. The reminder then does not show.
	}

	const go = async (path: string) => {
		await whenLoaded(win);
		navigateInApp(navHost, path);
	};

	const deps: PushDeps = {
		plugin: push,
		platform,
		deviceLabel: `${platform === 'ios' ? 'iPhone' : 'Android'} app ${version} (${build})`.trim(),
		storage: local,
		request: async (method, path, body, headers) => {
			const ctrl = new AbortController();
			const timer = win.setTimeout(() => ctrl.abort(), REQUEST_TIMEOUT_MS);
			try {
				const res = await win.fetch(path, {
					method,
					credentials: 'same-origin',
					headers: { Accept: 'application/json', ...(body === undefined ? {} : { 'Content-Type': 'application/json' }), ...headers },
					body: body === undefined ? undefined : JSON.stringify(body),
					signal: ctrl.signal
				});
				let answer: unknown = null;
				if (res.ok && res.status !== 204) {
					try {
						answer = await res.json();
					} catch {
						answer = null;
					}
				}
				return { status: res.status, body: answer };
			} finally {
				win.clearTimeout(timer);
			}
		},
		digest: async (text) => {
			const bytes = new Uint8Array(await win.crypto.subtle.digest('SHA-256', new TextEncoder().encode(text)));
			return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
		},
		cookies: () => win.document.cookie,
		navigate: (path) => void go(path),
		now: () => Date.now(),
		log
	};

	// Badge: the count of unread notifications on the app icon. The Profile button shows the same count.
	const badgeDeps: BadgeDeps = {
		badge: typeof shellPlugin?.setBadge === 'function' ? { setBadge: (o) => shellPlugin.setBadge!(o) } : undefined,
		get: async (path) => {
			const res = await win.fetch(path, { method: 'GET', credentials: 'same-origin', headers: { Accept: 'application/json' } });
			let body: unknown = null;
			if (res.status === 200) {
				try {
					body = await res.json();
				} catch {
					body = null;
				}
			}
			return { status: res.status, body };
		},
		log
	};

	let listeners: PushListeners | null = null;
	win.scoutShell = Object.freeze({
		platform,
		build,
		version,
		enablePush: () => enablePush(deps),
		pushState: () => pushState(deps),
		disablePush: async () => {
			const result = await disablePush(deps);
			// The token is not valid after this call. A later resume must not send it for the next person.
			listeners?.forget();
			return result;
		},
		setBadge: (count: number) => setBadge(badgeDeps, count)
	});

	// Links: a universal link (appUrlOpen) and a link from the mail frame (ScoutShell appLink).
	const openUrl = (url: string | undefined) => {
		const path = appPathFromUrl(url);
		if (path) void go(path);
	};
	try {
		await app?.addListener('appUrlOpen', (e: URLOpenListenerEvent) => openUrl(e.url));
		await shellPlugin?.addListener('appLink', (e) => {
			if (e.path) void go(e.path);
			else openUrl(e.url);
		});
	} catch {
		log('Scout shell: the link listeners failed to start.');
	}

	// Restore the last view after a restart, or after the offline page. A launch link has priority.
	const restoreMarked = win.location.hash === RESTORE_HASH;
	if (restoreMarked) win.history.replaceState(win.history.state, '', win.location.pathname + win.location.search);
	const cold = isColdStart(session);
	let launchPath: string | null = null;
	if (cold) {
		try {
			launchPath = appPathFromUrl((await app?.getLaunchUrl())?.url);
		} catch {
			launchPath = null;
		}
	}
	if (launchPath) {
		void go(launchPath);
	} else if (cold || restoreMarked) {
		const path = pathToRestore(local, win.location.pathname, Date.now());
		if (path) void go(path);
	}

	// Push.
	listeners = await attachPushListeners(deps).catch(() => null);
	void refreshPush(deps);
	void refreshBadge(badgeDeps);

	// Resume and pause.
	const clock = new BackgroundClock();
	const remember = () => recordPath(local, win.location.pathname + win.location.search + win.location.hash, Date.now());
	const remind = () => {
		const level = reminderLevel(buildAgeDays(build, Date.now()));
		const text = platform === 'ios' ? reminderText(level, build) : null;
		if (text && takeReminderSlot(local, Date.now())) void whenLoaded(win).then(() => showReminder(win, text));
	};
	try {
		await app?.addListener('pause', () => {
			clock.pause(Date.now());
			remember();
		});
		await app?.addListener('resume', () => {
			const backgroundMs = clock.resume(Date.now());
			win.dispatchEvent(new CustomEvent(RESUME_EVENT, { detail: { backgroundMs } }));
			// First send a token that had no session. Then register again, because a logout stops the registration.
			// The registration gives the token again. uploadToken skips it when nothing changed.
			void (listeners?.retry() ?? Promise.resolve()).catch(() => {}).then(() => refreshPush(deps));
			// The person can have read the notifications on an other device. Read the count again.
			void refreshBadge(badgeDeps);
			remind();
		});
	} catch {
		log('Scout shell: the resume listeners failed to start.');
	}
	win.addEventListener('pagehide', remember);
	win.addEventListener('popstate', remember);
	remind();
}

if (typeof window !== 'undefined') void startShell(window as ShellWindow);
