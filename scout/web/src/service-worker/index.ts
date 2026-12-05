// Service worker of the installed web app (MOB-01, PLAN.md section 10 item 1).
//
// Parts:
// - App shell cache: the built app files and the icons. A new build gets a new cache. The old cache goes.
// - Page loads: network first. Without a network, the last app page from the cache.
// - Push: each push shows one notification. A tap opens the app path of the push.
//   A push with a badge value also sets the count on the app icon.
//
// Rules:
// - The worker never stores an /api/ response, a tile or a request to an other host. Data stays fresh,
//   and the cache holds no personal data.
// - The worker does not handle a server page or a server endpoint (lib/pwa/shell-paths.ts). The OAuth
//   consent page /authorize is such a page. It must not go into the cache and must not replace the app shell.
// - The worker sends no request of its own, except the precache of the app files at install.
// src/service-worker/tsconfig.json gives the WebWorker types.
import { version } from '$app/env';
import { assets, immutable } from '$app/manifest';
import { self as sw } from '$app/service-worker';
import { readPush } from '../lib/push/payload';
import { isAppPath } from '../lib/pwa/shell-paths';

const CACHE = `scout-shell-${version}`;
const SHELL_KEY = '/__shell';
// Map fonts and sprites stay out. The map loads them when it needs them.
// The web manifest stays out too. The server sets its app name (app-test has its own name), so it must be fresh.
const PRECACHE = [...immutable, ...assets].map((f) => '/' + f.path.replace(/^\/+/, '')).filter((p) => !p.startsWith('/map/') && p !== '/manifest.webmanifest');
const PRECACHED = new Set(PRECACHE);

sw.addEventListener('install', (event) => {
	event.waitUntil(
		caches
			.open(CACHE)
			.then((cache) => cache.addAll(PRECACHE))
			.then(() => sw.skipWaiting())
	);
});

sw.addEventListener('activate', (event) => {
	event.waitUntil(
		caches
			.keys()
			.then((keys) => Promise.all(keys.filter((k) => k.startsWith('scout-shell-') && k !== CACHE).map((k) => caches.delete(k))))
			.then(() => sw.clients.claim())
	);
});

async function page(request: Request): Promise<Response> {
	const cache = await caches.open(CACHE);
	try {
		const response = await fetch(request);
		// Second guard: store only an app page. A redirect can end at a server page, so check the final URL also.
		const appPage = isAppPath(new URL(request.url).pathname) && (!response.url || isAppPath(new URL(response.url).pathname));
		if (appPage && response.ok && response.headers.get('content-type')?.includes('text/html')) {
			await cache.put(SHELL_KEY, response.clone());
		}
		return response;
	} catch (err) {
		const cached = await cache.match(SHELL_KEY);
		if (cached) return cached;
		throw err;
	}
}

async function asset(request: Request): Promise<Response> {
	const cache = await caches.open(CACHE);
	const cached = await cache.match(request);
	if (cached) return cached;
	const response = await fetch(request);
	// The build step adds /_app/boot.<hash>.js after the manifest. Its name changes with its content.
	if (response.ok && new URL(request.url).pathname.startsWith('/_app/')) await cache.put(request, response.clone());
	return response;
}

sw.addEventListener('fetch', (event) => {
	const request = event.request;
	if (request.method !== 'GET') return;
	const url = new URL(request.url);
	if (url.origin !== sw.location.origin || !isAppPath(url.pathname)) return;
	if (request.mode === 'navigate') {
		event.respondWith(page(request));
	} else if (PRECACHED.has(url.pathname) || url.pathname.startsWith('/_app/')) {
		event.respondWith(asset(request));
	}
});

/** Set the count on the app icon. A browser without the Badging API does nothing. */
async function setBadge(count: number): Promise<void> {
	const nav = sw.navigator as WorkerNavigator & { setAppBadge?: (n?: number) => Promise<void>; clearAppBadge?: () => Promise<void> };
	try {
		if (count > 0) await nav.setAppBadge?.(count);
		else await nav.clearAppBadge?.();
	} catch {
		// The badge is optional. The notification still shows.
	}
}

sw.addEventListener('push', (event) => {
	const note = readPush(event.data?.text());
	// iOS and Chrome need one visible notification for each push.
	const shown = sw.registration.showNotification(note.title, {
		body: note.body,
		tag: note.tag,
		icon: '/icons/icon-192.png',
		badge: '/icons/icon-192.png',
		data: { url: note.url }
	});
	event.waitUntil(note.badge === undefined ? shown : Promise.all([shown, setBadge(note.badge)]));
});

sw.addEventListener('notificationclick', (event) => {
	event.notification.close();
	const path = readPush(JSON.stringify({ url: (event.notification.data as { url?: unknown } | null)?.url })).url;
	const target = new URL(path, sw.location.origin).href;
	event.waitUntil(
		sw.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(async (list) => {
			for (const client of list) {
				if (new URL(client.url).origin !== sw.location.origin) continue;
				await client.focus();
				if ('navigate' in client) await (client as WindowClient).navigate(target);
				return;
			}
			await sw.clients.openWindow(target);
		})
	);
});
